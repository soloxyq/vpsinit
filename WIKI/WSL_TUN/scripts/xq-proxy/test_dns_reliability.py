#!/usr/bin/env python3
"""Offline controller regressions: temporary files, fake kernel, no network/root.

The fake kernel answers only the exact commands the controller is expected to
issue, by their absolute paths, and runs no process. Sockets (but for their address
conversions), subprocesses and syslog are replaced too, so no test reaches the
network, the journal or the host configuration. The SOCKS5 handshake probe, which
the controller hands to runuser as Python source, is run in this process against a
simulated Karing port. The tests of what an interpreter imports run /usr/bin/python3
itself, and the one of an ordinary account's invocation runs the controller as the
non-root user running the tests; neither gets past what it shows.
"""
import ast
import base64
import builtins
import contextlib
import copy
import errno
import fcntl
import hashlib
import importlib.util
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import syslog
import tempfile
import time
import traceback
from types import SimpleNamespace
import unittest
from unittest import mock

CONTROLLER = Path(__file__).with_name('xq-proxyctl')
if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
    CONTROLLER = Path(sys.argv.pop(1))

DNS_MARK = 0x02000000
DELETE_TABLE = 'delete table inet xq_proxy\n'
CONNTRACK_DELETE = ('-D', '-f', 'ipv4', '--zone', '20262', '--mark', '0x2000000/0x2000000')
CONNTRACK_MAPPINGS = ('-L', '-f', 'ipv4', '--zone', '20262', '--mark', '0x2000000/0x2000000')
ZONE_ENTRY = ('udp      17 25 src=127.0.0.1 dst=10.255.255.254 sport=40000 dport=53 src=127.0.0.1 '
              'dst=127.0.0.1 sport=40 dport=40000 mark={mark} zone=20262 use=1')
# What conntrack-tools 1.4.6 prints when its delete reaches an entry that has gone since its dump.
DELETE_STOPPED = "conntrack v1.4.6 (conntrack-tools): Operation failed: such conntrack doesn't exist"
# Routes of table 20260 as ip -j prints them (names, not ip -N numbers).
TUN_ROUTE = {'dst': 'default', 'dev': 'xq-tun', 'scope': 'link', 'flags': []}
BLACKHOLE_ROUTE = {'type': 'blackhole', 'dst': 'default', 'metric': 32760, 'flags': []}
UNREACHABLE_ROUTE = {'type': 'unreachable', 'dst': 'default', 'dev': 'lo', 'metric': 1024, 'flags': [], 'pref': 'medium'}
ROUTE_NUMBERS = {'blackhole': '6', 'unreachable': '7'}
TUN_READY = ([('172.30.255.1', 30)], True)
START_LIMIT_HIT = ('Job for xq-proxy.service failed because start of the service was attempted too often.\n'
                   'See "systemctl status xq-proxy.service" and "journalctl -xeu xq-proxy.service" for details.\n'
                   'To force a start use "systemctl reset-failed xq-proxy.service"\n'
                   'followed by "systemctl start xq-proxy.service" again.')
PROBE_OK = (True, '成功（默认 DNS 10.255.255.254，example.com A）')
DNS_TAKEOVER = 'DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver'
CHECK_OK = '配置检查：DNS 入口、接管规则、路由和运行版本正常'
NOT_PROBED = '默认 DNS 连通性：未探测（先修复配置异常）'
NEED_CONNTRACK = '需要安装 conntrack，才能精确清理本功能的 DNS 映射；未改变网络'
UNCHANGED = '；未改变网络'
KARING_FAILED = 'Karing 172.21.32.1:4066 SOCKS5 握手失败：'
REFUSED = 'ConnectionRefusedError: [Errno 111] Connection refused'
OFF_HINT = '未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。'
BAD_BASELINE = '原 DNS 备份无效，且无法核实 WSL 原 DNS；保留保护规则，拒绝误恢复 TUN DNS'
# Read-only probes by which ON decides whether it starts from a clean OFF (conntrack,
# when it is installed, is also asked for leftover DNS mappings).
RESIDUE_PROBES = [('systemctl','show','--property=ActiveState','--property=SubState','xq-proxy.service'),
                  ('nft','-j','list','tables'),
                  ('ip','-N','-j','-4','rule','show'), ('ip','-N','-j','-4','route','show','table','all'),
                  ('ip','-N','-j','-6','rule','show'), ('ip','-N','-j','-6','route','show','table','all')]
PENDING = '开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：'
BLOCKING = '防直连规则停在只阻断形态：新 DNS 被拒绝，不是直连；其余流量除私网地址外只能经 TUN 走代理，否则被拒绝'
GUARD_LOST_HINT = ('防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连。'
                   '请执行 sudo xq-proxyctl on 重建，或执行 sudo xq-proxyctl off 恢复原网络。')
BLOCKING_WAYS = '。处理好这一项之后请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'
STALE_GUARD = ('已加载的防直连规则不是本版本控制器生成的规则（升级后尚未重新加载）；'
               '防直连仍然有效，请执行 xq_proxyon 重新加载')
CORE_MARK = 0x04000000
CT_CONFLICT = ('其他 nft 表使用 conntrack mark/zone，无法确认 DNS zone 20262、标记 0x02000000 和核心连接标记 '
               '0x04000000 无冲突；拒绝覆盖')
# The one listing of the entry port: TCP and UDP, the socket's uid and inode (-e), no processes.
SS_ENTRY = ('ss','-H','-l','-n','-e','-t','-u','sport','=',':40')
# The same with the processes (-p), which only the controller before 2026-11-27 asked for: the fake
# kernel answers it as ss does, so that a test can show what that controller made of it.
SS_WITH_PROCESSES = ('ss','-H','-l','-n','-e','-p','-t','-u','sport','=',':40')
# As ss prints it for root: the socket's uid (left out for uid 0), inode, and what follows (its
# cgroup among it, a path its owner names); the process holding it is in the fake /proc.
FOREIGN_LISTENER = ('udp   UNCONN 0      0      127.0.0.1:40 0.0.0.0:* '
                    'ino:52011 sk:3005 cgroup:/system.slice/dnsmasq.service <->')
FOREIGN_HOLDER = (777, 'dnsmasq')
PORT_TAKEN = 'DNS 端口 40 已被其他进程占用，拒绝启用：udp 127.0.0.1:40 由 dnsmasq（pid 777）以 uid 0 监听'
ENTRY_TAKEN = 'DNS 入口端口 40 上有不属于代理核心的监听：'
FOREIGN_MARK_RULE = {'rule': {'family': 'ip', 'table': 'mangle', 'chain': 'output',
                              'expr': [{'match': {'op': '==', 'left': {'ct': {'key': 'mark'}}, 'right': 1}},
                                       {'accept': None}]}}
TUN_ROUTE_REPLACE = ('ip','-4','route','replace','default','dev','xq-tun','table','20260')
BLACKHOLE_REPLACE = ('ip','-4','route','replace','blackhole','default','metric','32760','table','20260')
TUN_QUERY = ('ip','-j','-4','address','show','dev','xq-tun')
RESTART = ('systemctl','restart','xq-proxy.service')
RESET_FAILED = ('systemctl','reset-failed','xq-proxy.service')
# Where the controller must find its tools: the fake kernel records each call by the
# tool's short name, and fails any command given by a bare name (found through PATH).
TOOLS = {'/usr/sbin/ip': 'ip', '/usr/sbin/nft': 'nft', '/usr/bin/ss': 'ss',
         '/usr/bin/systemctl': 'systemctl', '/usr/sbin/runuser': 'runuser'}
# The one systemctl show of the core unit as systemd has it loaded (unit_fault()), of its ActiveState,
# and of the boot-reset unit's persistence.
UNIT_SHOW = ('systemctl','show','--property=AmbientCapabilities','--property=CapabilityBoundingSet',
             '--property=NeedDaemonReload','--property=ExecStartPreEx','--property=ExecStartPostEx',
             'xq-proxy.service')
CORE_STATE_SHOW = ('systemctl','show','--property=ActiveState','--property=SubState','xq-proxy.service')
BOOT_UNIT_SHOW = ('systemctl','show','--property=LoadState','--property=UnitFileState','--property=FragmentPath',
                  '--property=DropInPaths','--property=NeedDaemonReload','xq-proxy-boot.service')
QUICK_CORE_SHOW = ('systemctl','show','--property=ActiveState','--property=SubState','--property=MainPID',
                   'xq-proxy.service')
INVOCATION_SHOW = ('systemctl','show','--property=InvocationID','--value','xq-proxy.service')
# What systemctl show prints for the unit of this version (lower case, its own order).
CORE_CAPS = 'cap_net_bind_service cap_net_admin cap_net_raw'
# One command of an Exec*Ex property as systemd 255 prints it: its path, argv and flags (+ is privileged).
HOOK = ('{{ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl {} ; flags={} ; '
        'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }}')
# Rules of a complete ON as ip -N -j lists them (iproute2 6.1, observed in a user and network namespace
# of its own): main as 254, the transport as ipproto-<number>, the IPv6 DNS rules with action 7 and no
# table, and no dstlen for the host-length 255.255.255.255.
LOCAL_RULE = {'priority': 0, 'src': 'all', 'table': '255'}
MAIN_RULE = {'priority': 32766, 'src': 'all', 'table': '254'}
DEFAULT_RULE = {'priority': 32767, 'src': 'all', 'table': '253'}
RULES4 = [LOCAL_RULE,
          {'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '20260'},
          {'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-6', 'dport': 53, 'table': '20260'},
          {'priority': 18390, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 8, 'iif': 'lo', 'table': '254'},
          {'priority': 18391, 'src': 'all', 'dst': '172.16.0.0', 'dstlen': 12, 'iif': 'lo', 'table': '254'},
          {'priority': 18392, 'src': 'all', 'dst': '192.168.0.0', 'dstlen': 16, 'iif': 'lo', 'table': '254'},
          {'priority': 18393, 'src': 'all', 'dst': '169.254.0.0', 'dstlen': 16, 'iif': 'lo', 'table': '254'},
          {'priority': 18394, 'src': 'all', 'dst': '224.0.0.0', 'dstlen': 4, 'iif': 'lo', 'table': '254'},
          {'priority': 18395, 'src': 'all', 'dst': '255.255.255.255', 'iif': 'lo', 'table': '254'},
          {'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'table': '254'},
          {'priority': 18401, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': '254'},
          {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'},
          MAIN_RULE, DEFAULT_RULE]
RULES6 = [LOCAL_RULE,
          {'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'action': '7'},
          {'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-6', 'dport': 53, 'action': '7'},
          {'priority': 18390, 'src': 'all', 'dst': 'fc00::', 'dstlen': 7, 'iif': 'lo', 'table': '254'},
          {'priority': 18391, 'src': 'all', 'dst': 'fe80::', 'dstlen': 10, 'iif': 'lo', 'table': '254'},
          {'priority': 18392, 'src': 'all', 'dst': 'ff00::', 'dstlen': 8, 'iif': 'lo', 'table': '254'},
          {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'},
          MAIN_RULE]
# Rule 18402 of every controller before 2026-11-28, the same in both families: for every input device.
LEGACY_RULE = {'priority': 18402, 'src': 'all', 'table': '20260'}
RESERVED4 = (18388, 18389, 18390, 18391, 18392, 18393, 18394, 18395, 18400, 18401, 18402)
RESERVED6 = (18388, 18389, 18390, 18391, 18392, 18402)
# The experiment the fake kernel's rules are checked against (test_the_fake_kernel_keeps_rules_as_the_kernel):
# these commands in `unshare --user --map-root-user --net` (only lo; uidrange 0-0, the one UID mapped
# there), then ip -N -j -4 rule show and ip -N -j -6 rule show, as they printed it.
OBSERVED_ADDS = [
    '-4 pref 18388 iif lo ipproto udp dport 53 lookup 20260', '-4 pref 18389 iif lo ipproto tcp dport 53 lookup 20260',
    '-6 pref 18388 iif lo ipproto udp dport 53 unreachable', '-6 pref 18389 iif lo ipproto tcp dport 53 unreachable',
    '-4 pref 18390 iif lo to 10.0.0.0/8 lookup main', '-4 pref 18391 iif lo to 172.16.0.0/12 lookup main',
    '-4 pref 18392 iif lo to 192.168.0.0/16 lookup main', '-4 pref 18393 iif lo to 169.254.0.0/16 lookup main',
    '-4 pref 18394 iif lo to 224.0.0.0/4 lookup main', '-4 pref 18395 iif lo to 255.255.255.255/32 lookup main',
    '-6 pref 18390 iif lo to fc00::/7 lookup main', '-6 pref 18391 iif lo to fe80::/10 lookup main',
    '-6 pref 18392 iif lo to ff00::/8 lookup main', '-4 pref 18400 iif xq-tun lookup main',
    '-4 pref 18401 uidrange 0-0 lookup main', '-4 pref 18402 lookup 20260', '-4 pref 18402 iif lo lookup 20260',
    '-6 pref 18402 lookup 20260', '-6 pref 18402 iif lo lookup 20260']
OBSERVED4 = ('[{"priority":0,"src":"all","table":"255"},{"priority":18388,"src":"all","iif":"lo","ipproto":"ipproto-17",'
             '"dport":53,"table":"20260"},{"priority":18389,"src":"all","iif":"lo","ipproto":"ipproto-6","dport":53,'
             '"table":"20260"},{"priority":18390,"src":"all","dst":"10.0.0.0","dstlen":8,"iif":"lo","table":"254"},'
             '{"priority":18391,"src":"all","dst":"172.16.0.0","dstlen":12,"iif":"lo","table":"254"},{"priority":18392,'
             '"src":"all","dst":"192.168.0.0","dstlen":16,"iif":"lo","table":"254"},{"priority":18393,"src":"all",'
             '"dst":"169.254.0.0","dstlen":16,"iif":"lo","table":"254"},{"priority":18394,"src":"all","dst":"224.0.0.0",'
             '"dstlen":4,"iif":"lo","table":"254"},{"priority":18395,"src":"all","dst":"255.255.255.255","iif":"lo",'
             '"table":"254"},{"priority":18400,"src":"all","iif":"xq-tun","iif_detached":null,"table":"254"},'
             '{"priority":18401,"src":"all","uid_start":0,"uid_end":0,"table":"254"},{"priority":18402,"src":"all",'
             '"table":"20260"},{"priority":18402,"src":"all","iif":"lo","table":"20260"},{"priority":32766,"src":"all",'
             '"table":"254"},{"priority":32767,"src":"all","table":"253"}]')
OBSERVED6 = ('[{"priority":0,"src":"all","table":"255"},{"priority":18388,"src":"all","iif":"lo","ipproto":"ipproto-17",'
             '"dport":53,"action":"7"},{"priority":18389,"src":"all","iif":"lo","ipproto":"ipproto-6","dport":53,'
             '"action":"7"},{"priority":18390,"src":"all","dst":"fc00::","dstlen":7,"iif":"lo","table":"254"},'
             '{"priority":18391,"src":"all","dst":"fe80::","dstlen":10,"iif":"lo","table":"254"},{"priority":18392,'
             '"src":"all","dst":"ff00::","dstlen":8,"iif":"lo","table":"254"},{"priority":18402,"src":"all",'
             '"table":"20260"},{"priority":18402,"src":"all","iif":"lo","table":"20260"},{"priority":32766,"src":"all",'
             '"table":"254"}]')
# Deletes as the kernel took them in the same namespace: the rules added (in order), the delete, its exit
# status, and the rules of that priority left, as ip -N -j listed them.
OBSERVED_DELETES = (
    (['-4 pref 18402 lookup 20260', '-4 pref 18402 iif lo lookup 20260'], '-4 pref 18402 lookup 20260', 0,
     [{'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'}]),
    (['-4 pref 18402 lookup 20260', '-4 pref 18402 iif lo lookup 20260'], '-4 pref 18402 iif lo lookup 20260', 0,
     [LEGACY_RULE]),
    (['-4 pref 18402 lookup 20260'], '-4 pref 18402 iif lo lookup 20260', 2, [LEGACY_RULE]),
    (['-4 pref 18402 iif lo lookup 20260', '-4 pref 18402 lookup 20260'], '-4 pref 18402 lookup 20260', 0,
     [LEGACY_RULE]),
    (['-4 pref 18395 to 255.255.255.255/32 lookup main', '-4 pref 18395 iif lo to 255.255.255.255/32 lookup main'],
     '-4 pref 18395 iif lo to 255.255.255.255/32 lookup main', 0,
     [{'priority': 18395, 'src': 'all', 'dst': '255.255.255.255', 'table': '254'}]),
    (['-4 pref 18395 iif lo to 255.255.255.255/32 lookup main'], '-4 pref 18395 iif lo to 255.255.255.255 lookup main',
     0, []),
    (['-4 pref 18388 iif lo ipproto tcp dport 53 lookup 20260', '-4 pref 18388 iif lo ipproto udp dport 53 lookup 20260'],
     '-4 pref 18388 iif lo ipproto udp dport 53 lookup 20260', 0,
     [{'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-6', 'dport': 53, 'table': '20260'}]),
    (['-6 pref 18388 iif lo ipproto udp dport 53 lookup 20260', '-6 pref 18388 iif lo ipproto udp dport 53 unreachable'],
     '-6 pref 18388 iif lo ipproto udp dport 53 unreachable', 0,
     [{'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '20260'}]),
    (['-6 pref 18388 iif lo ipproto udp dport 53 unreachable'], '-6 pref 18388 iif lo ipproto udp dport 53 lookup 20260',
     2, [{'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'action': '7'}]),
    (['-4 pref 18402 iif eth0 lookup 20260', '-4 pref 18402 iif lo lookup 20260'], '-4 pref 18402 iif lo lookup 20260', 0,
     [{'priority': 18402, 'src': 'all', 'iif': 'eth0', 'iif_detached': None, 'table': '20260'}]),
    (['-4 pref 18390 iif lo to 10.0.0.0/8 fwmark 1 lookup main', '-4 pref 18390 iif lo to 10.0.0.0/8 lookup main'],
     '-4 pref 18390 iif lo to 10.0.0.0/8 lookup main', 0,
     [{'priority': 18390, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 8, 'iif': 'lo', 'table': '254'}]))
# The entry of every controller before the one that records it.
LEGACY_ENTRY = ZONE_ENTRY.replace('sport=40 ', 'sport=1053 ')
THRESHOLD_FAULT = ('net.ipv4.ip_unprivileged_port_start 为 {}：普通用户可以绑定 DNS 入口 127.0.0.1:40，'
                   '无法保证入口只属于代理核心；请把它恢复为大于 40 的值（内核默认 1024）')
UNIT_FAULT = ('xq-proxy.service 的 {} 没有 CAP_NET_BIND_SERVICE：代理核心无法监听 DNS 入口 127.0.0.1:40。'
              '请安装本版本的服务单元并执行 systemctl daemon-reload')
# The same remedy for a unit without its hooks, run as root and failing the start, or not reloaded.
UNIT_REMEDY = '。请安装本版本的服务单元并执行 systemctl daemon-reload'
HOOK_MISSING = 'xq-proxy.service 没有以特权（+）执行的 {}=+/usr/local/sbin/xq-proxyctl {}'
NOT_RELOADED = 'xq-proxy.service 的单元文件已改动、尚未重新载入（NeedDaemonReload={}）'

FOURTH_ONLY = ('默认 resolver 缺少 IPv4 DNS：glibc 只使用前 3 个 nameserver，它们都是被阻断的 IPv6，'
               '后面的 IPv4 不会被查询')
GLIBC_DEFAULT_NOTE = 'glibc 在 {} 中没有找到可用的 nameserver，使用默认的 127.0.0.1；它的查询同样被接管'
MOVE_PENDING = ('DNS 入口已改为 127.0.0.1:40，记录中的 DNS 映射仍可能指向旧入口 127.0.0.1:1053'
                '（任何用户都能监听的端口）；请执行 xq_proxyon 迁移')
MOVE_EVENT = ('DNS entry moves from 127.0.0.1:1053 to 127.0.0.1:40: block-only guard loaded, '
              'mappings to the old entry are deleted')
NOT_COMPLETE = PENDING + '代理核心没有启动完成，或还没有附加路由。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'
# An ON that did not complete, whose core has since started with its routes attached (attach confirmed it).
RESTARTED = '上一次 xq_proxyon 没有完成；核心随后已启动并附加路由（systemd 自动重启，或该次开启在确认后被中断）。请执行 xq_proxyon 完成开启'
NO_RECORD = '没有本次核心启动的加载记录（核心不是由当前版本的服务单元启动的）'
UNCONFIRMED = '核心的这次启动没有完成确认'
NOT_RECORDED = '核心启动期间配置或二进制被修改，或核心不是由本版本服务单元启动；guard 保留，拒绝附加路由'
NEED_ROOT = ('需要 root 权限：请用 sudo 执行（sudo /usr/local/sbin/xq-proxyctl on|off|status|check），'
             '或在 Bash 中使用 xq_proxyon、xq_proxyoff、xq_proxystatus')
INCOMPLETE_OFF = ('上一次关闭没有完成，本功能的残留配置仍在：请执行 xq_proxyoff（sudo xq-proxyctl off）完成清理；'
                  '要开启代理，请在它完成之后再执行 xq_proxyon。')
SYSTEM_STATE = ('systemctl','show','--property=SystemState','--value')
ZONE_LIST = ('-L', '-f', 'ipv4', '--zone', '20262')
CORE_MARK_DELETE = ('-D', '-f', 'ipv4', '--zone', '20262', '--mark', '0x4000000/0x4000000')
# Flows this feature's rules put in the zone without either mark: what the kernel sends from the
# entry for a closed socket (no socket UID, so no core mark), and a late answer of the old entry,
# whose guard put it in the zone unmarked.
SOCKETLESS_FROM_ENTRY = ('tcp      6 117 TIME_WAIT src=127.0.0.1 dst=10.255.255.254 sport=40 dport=41000 '
                         'src=10.255.255.254 dst=127.0.0.1 sport=41000 dport=40 mark=0 zone=20262 use=1')
LATE_OLD_ANSWER = ('udp      17 27 src=127.0.0.1 dst=10.255.255.254 sport=1053 dport=42000 [UNREPLIED] '
                   'src=10.255.255.254 dst=127.0.0.1 sport=42000 dport=1053 mark=0 zone=20262 use=1')
TO_THE_ENTRY = ('udp      17 20 src=127.0.0.1 dst=127.0.0.1 sport=43000 dport=40 [UNREPLIED] '
                'src=127.0.0.1 dst=127.0.0.1 sport=40 dport=43000 mark=0 zone=20262 use=1')
# Someone else's: neither mark, neither entry in either tuple, and its original tuple not to port 53.
FOREIGN_FLOW = ('udp      17 29 src=192.0.2.7 dst=192.0.2.8 sport=5000 dport=6000 [UNREPLIED] '
                'src=192.0.2.8 dst=192.0.2.7 sport=6000 dport=5000 mark=1 zone=20262 use=1')
FOREIGN_IN_ZONE = ('DNS conntrack zone 20262 存在不属于本功能的连接（{} 条）：xq_proxyon 会因此拒绝启用；'
                   'xq_proxyoff 不会删除不属于本功能的连接，请核对它们的来源，或等它们过期')
# What the block-only guard leaves in the zone: it classifies TCP and UDP to port 53 (dns_zone_output)
# and translates and marks nothing. The last ACK of a TCP query whose socket has closed and whose
# mapping it saw deleted, sent through the TUN: neither mark, neither entry, as the kernel lists it
# (tests/netns-check.py, block-only group).
BLOCK_ONLY_LEFTOVER = ('tcp      6 299 ESTABLISHED src=172.30.255.1 dst=203.0.113.53 sport=58726 dport=53 [UNREPLIED] '
                       'src=203.0.113.53 dst=172.30.255.1 sport=53 dport=58726 mark=0 zone=20262 use=1')
# What OFF prints after its status when it has completed, but what is in the DNS zone keeps an ON from it.
ZONE_AFTER_OFF = ('警告：关闭已完成；上面列出的 DNS conntrack zone 问题不影响现在的网络，'
                  '但下一次 xq_proxyon 会因此拒绝启用')
# What OFF's completion event says it took away, from a healthy ON: every rule and both IPv4 routes of this
# feature (the IPv6 unreachable goes too, but table 20260 of the fake kernel lists it alone), its guard, its core.
OFF_DONE = ' (17 rules, 2 routes, guard table deleted, core stopped)'
ZONE_KEEPS_ON = ('owned DNS mappings, routes and guard removed, but the DNS conntrack zone keeps the next ON from starting'
                 + OFF_DONE + '; ')
LOCK_BUSY = '另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 {}；请等它结束后重试'
CONTROLLER_ID = 'controller ' + hashlib.sha256(CONTROLLER.read_bytes()).hexdigest()[:12]
USAGE = 'Usage: xq-proxyctl on|off|status [--local|--upstream|--quick|--fingerprint]|check|fingerprint'
# 2026-12-10 (revision E, item 5): what check says last, by its exit status.
CHECK_OFF_CLEAN = '检查结果：3（代理为 OFF：不经代理，按设计直连）'
CHECK_OFF_LISTED = '检查结果：3（代理为 OFF：不经代理；上文列出的问题可能让网络不通或让 xq_proxyon 被拒绝，请按上文处理）'
CHECK_HEALTHY_LINE = '检查结果：0（已开启，配置完整，默认 DNS 正常）'
CHECK_BLOCKED_LINE = '检查结果：1（已开启，防直连规则已核实：有上文列出的问题，流量或 DNS 可能不通，但不会直连）'
CHECK_MISSING_LINE = '检查结果：2（防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连）'
CHECK_ALTERED_LINE = '检查结果：2（已加载的防直连规则与记录不一致：无法确认没有直连）'
CHECK_UNVERIFIED_LINE = '检查结果：2（无法核实防直连规则：无法确认没有直连）'
CHECK_CHANGED_LINE = '检查结果：2（检查期间防直连规则发生了变化或无法再次核实：无法确认没有直连）'
CHECK_UNFINISHED = '检查结果：2（未能完成检查：{}；不能确认没有直连）'
ALTERED_NOTE = ('说明：规则被改动不一定会直连（例如清空规则链后默认策略仍是丢弃；nft 升级改变列表格式也会显示为改动），'
                '但改动后的规则未经核实，无法确认没有直连')
REBUILD = '处理：执行 xq_proxyon 重建防直连规则，或执行 xq_proxyoff 恢复原网络'
RELOAD = '处理：执行 xq_proxyon 重新加载防直连规则，或执行 xq_proxyoff 恢复原网络'
RELOAD_AND_CHECK = RELOAD + '；然后再执行 sudo xq-proxyctl check 复查'
FIND_OUT = '处理：先查明上面无法核实的原因（列出 nft 规则表的命令能否执行），再执行 sudo xq-proxyctl check 复查'
FINISH_OFF = '处理：执行 xq_proxyoff 完成关闭（状态记录曾损坏，恢复尚未完成；xq_proxyon 会拒绝开启）'
CHECK_BUSY = ('检查结果：4（已跳过：另一个 xq-proxyctl 正在执行，控制锁被占用；这不算失败，'
              '请稍后再执行 sudo xq-proxyctl check）')
# 2026-12-10 (revision E, item 18): the upstream probe past the core, and what its answer means. The
# seconds a probe took, as a test's frozen clock (Clock()) has them.
UPSTREAM = '上游 DoH 探测（以 xq-proxy 身份绕过核心，经 Karing 直接发出）：'
UPSTREAM_OK = UPSTREAM + '成功（经 Karing 172.21.32.1:4066，cloudflare-dns.com（1.1.1.1:443）的 TLS 与 DoH 查询正常）'
TOOK = '（用时 0.0 秒）'
UNTOLD = '：无法判断上游'
NOT_COMPARED = UPSTREAM + '未进行（默认 DNS 探测没有发出查询，无法对照）'
RERUN = '默认 DNS 复测：'
CORE_SUSPECT = ('判断：绕过核心、经 Karing 的同一 DoH 查询正常（用时 0.0 秒），默认 DNS 复测仍失败：故障多半在 WSL 内，'
              '即代理核心（sing-box）或它的 DNS 接管（包括其他程序的 nft 规则）。可执行 sudo systemctl restart '
              'xq-proxy.service 重启核心（防直连规则保持，重启期间断网而不直连，已有的代理连接会断开），然后执行 '
              'xq_proxystatus 复查；xq_proxyon 不会重启仍在运行的核心')
RECOVERED = '判断：复测时默认 DNS 已恢复：首次查询多半因上游慢或核心刚启动而超时；稍后执行 xq_proxystatus 复查'
NOT_THE_CORE = '，而不是 WSL 内的代理核心'
CORE_TO_KARING = ('ip','-N','-j','-4','route','get','172.21.32.1','uid','999','ipproto','tcp','dport','4066')
TIMED_OUT = (False, '10.255.255.254: timed out')


DELETE_DNS_NAT = ('nft', 'delete', 'chain', 'inet', 'xq_proxy', 'dns_nat_output')


def upgrade_module():
    """upgrade.py of this directory (whatever controller the tests run), for its own view of a clean OFF."""
    spec = importlib.util.spec_from_file_location('upgrade_under_test', Path(__file__).with_name('upgrade.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def given(call):
    """A call as the fake kernel records it, as the controller gives it: by the tool's absolute path."""
    paths = {name: path for path, name in TOOLS.items()}
    return [paths.get(call[0], call[0]), *call[1:]]


def sha256(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def invocation(start):
    """The $INVOCATION_ID systemd gives one start of the core unit: 32 lowercase hexadecimal digits."""
    return sha256(f'xq-proxy.service start {start}')[:32]


# ip -N -j shows tables and transports by number whatever names they were given by.
TABLE_NUMBERS = {'local': '255', 'main': '254', 'default': '253'}
PROTOCOL_NUMBERS = {'udp': 'ipproto-17', 'tcp': 'ipproto-6'}
# The order in which ip prints the attributes of a rule.
RULE_KEYS = ('priority', 'src', 'dst', 'dstlen', 'fwmark', 'iif', 'uid_start', 'uid_end', 'ipproto', 'dport',
             'table', 'action')


def kernel_rule(family, words):
    """The rule that the words of an ip rule add or del (from pref on) name, as ip -N -j shows it: in ip's
    order, the table and transport by number, unreachable as action 7, and a destination of host length
    without its length."""
    words, rule = list(words), {'src': 'all'}
    if words[:1] != ['pref']:
        raise AssertionError('Unexpected simulated ip rule: ' + repr(words))
    while words:
        key = words.pop(0)
        if key == 'unreachable':
            rule['action'] = '7'
            continue
        if not words:
            raise AssertionError('Unexpected simulated ip rule selector: ' + repr(key))
        value = words.pop(0)
        if key == 'pref':
            rule['priority'] = int(value)
        elif key == 'iif':
            rule['iif'] = value
        elif key == 'to':
            network = ipaddress.ip_network(value)
            if network.version != (4 if family == '-4' else 6):
                raise AssertionError('simulated ip rule of the other family: ' + repr(value))
            rule['dst'] = str(network.network_address)
            if network.prefixlen != network.max_prefixlen:
                rule['dstlen'] = network.prefixlen
        elif key == 'uidrange':
            start, end = value.split('-')
            rule.update(uid_start=int(start), uid_end=int(end))
        elif key == 'ipproto':
            rule['ipproto'] = PROTOCOL_NUMBERS[value]
        elif key == 'dport':
            rule['dport'] = int(value)
        elif key == 'fwmark':
            rule['fwmark'] = hex(int(value, 0))
        elif key == 'lookup':
            rule['table'] = TABLE_NUMBERS.get(value, value)
        else:
            raise AssertionError('Unexpected simulated ip rule selector: ' + repr(key))
    return {key: rule[key] for key in RULE_KEYS if key in rule}


def deleted_by(rule, wanted, family):
    """Whether the kernel's delete of the rule wanted names (kernel_rule()) may take rule: what the delete
    names has to be equal, a destination by address and length, and everything else is a wildcard."""
    host = 32 if family == '-4' else 128
    for key, value in wanted.items():
        if key == 'dst':
            if (rule.get('dst'), rule.get('dstlen', host)) != (value, wanted.get('dstlen', host)):
                return False
        elif key not in ('src', 'dstlen') and rule.get(key) != value:
            return False
    return True


class Interrupted(BaseException):
    """The controller stopped where it stood (SIGKILL, a closed terminal): nothing after it runs."""


def marked(entry, bit=DNS_MARK):
    mark = next((part[5:] for part in entry.split() if part.startswith('mark=')), '0')
    return bool(int(mark, 0) & bit)


def original_tuple(entry):
    """(protocol, src, dst, sport, dport) of a conntrack -L line: the first of its two tuples."""
    fields, found = entry.split(), {}
    for field in fields[1:]:
        key, _, value = field.partition('=')
        if key in ('src', 'dst', 'sport', 'dport'):
            found.setdefault(key, value)
    return (fields[0], *(found.get(key) for key in ('src', 'dst', 'sport', 'dport')))


def chains(text, kind='chain'):
    """Map each chain (or set) of an nft guard text to its stripped, non-empty lines."""
    result, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(kind + ' ') and line.endswith('{'):
            current = result.setdefault(line.split()[1], [])
        elif line == '}':
            current = None
        elif line and current is not None:
            current.append(line)
    return result


class NoHostAccess:
    """Replaces a host-facing module: any use fails the test instead of escaping."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attribute):
        raise AssertionError(f'offline test attempted {self._name}.{attribute}')


class AddressConversions:
    """socket's address conversions: pure functions, which reach nothing outside this process."""
    AF_INET, AF_INET6 = socket.AF_INET, socket.AF_INET6
    inet_aton = staticmethod(socket.inet_aton)
    inet_pton = staticmethod(socket.inet_pton)
    inet_ntop = staticmethod(socket.inet_ntop)


class PureSocket(AddressConversions, NoHostAccess):
    """socket for the controller: its address conversions work, any other use fails the test."""


class PureSubprocess(NoHostAccess):
    """subprocess for the controller: its exception classes, which name a failure and run nothing; any
    other use fails the test (the controller's commands reach the fake kernel through run())."""
    SubprocessError, TimeoutExpired = subprocess.SubprocessError, subprocess.TimeoutExpired


class Clock:
    """time for a bounded wait: sleep() moves monotonic() on instead of waiting."""

    def __init__(self):
        self.now, self.slept, self.on_sleep = 1000.0, [], None

    def time(self):
        return time.time()

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.slept))


class Euid:
    """os as main() sees it: the real module, but for the effective UID."""

    def __init__(self, euid):
        self.euid = euid

    def __getattr__(self, name):
        return getattr(os, name)

    def geteuid(self):
        return self.euid


class FakeSyslog:
    """Records the controller's journal events instead of writing to /dev/log."""
    LOG_INFO, LOG_WARNING, LOG_ERR = syslog.LOG_INFO, syslog.LOG_WARNING, syslog.LOG_ERR
    LOG_PID, LOG_DAEMON = syslog.LOG_PID, syslog.LOG_DAEMON

    def __init__(self):
        self.idents, self.records = set(), []

    def openlog(self, ident, logoption, facility):
        self.idents.add((ident, logoption, facility))

    def syslog(self, priority, message):
        self.records.append((priority, message))


class FakeResolverNetwork(AddressConversions):
    """socket stand-in for dns_probe: per-server answers, every datagram recorded."""
    SOCK_DGRAM = socket.SOCK_DGRAM

    def __init__(self, answers):
        self.answers, self.sent, self.timeouts = answers, [], []

    def socket(self, family, kind):
        assert (family, kind) == (socket.AF_INET, socket.SOCK_DGRAM)
        return FakeDatagram(self)


class FakeDatagram:
    def __init__(self, network):
        self.network, self.server = network, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, value):
        self.network.timeouts.append(value)

    def connect(self, address):
        self.server = address

    def send(self, packet):
        self.network.sent.append((self.server, packet))
        return len(packet)

    def recv(self, size):
        answer = self.network.answers[self.server[0]]
        if isinstance(answer, BaseException):
            raise answer
        return answer(self.network.sent[-1][1])


def dns_answer(flags=0x8180, questions=1, answers=1, same_id=True):
    """Build a reply to the probe's query: header, echoed question, one A record."""
    def build(query):
        ident = query[:2] if same_id else bytes(b ^ 0xff for b in query[:2])
        return (ident + struct.pack('!HHHHH', flags, questions, answers, 0, 0) + query[12:]
                + b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x5d\xb8\xd7\x0e')
    return build


class FakeKernel:
    """Answers only the exact commands the controller is expected to issue."""

    def __init__(self, conntrack, core, sysctl=None, unit_dir=None):
        self.conntrack, self.core_path = conntrack, core
        self.calls = []
        self.loads = []                 # rulesets applied with nft -f
        self.core = True
        self.guard = True
        self.link_up = True             # the core's TUN exists, has 172.30.255.1/30 and is up
        # States the TUN passes through, one per "ip -j -4 address show dev xq-tun":
        # None (no such device) or (addresses, up). The last one taken stays.
        self.tun_script = []
        self.on_tun_query = None
        self.sysctl = sysctl            # the fake /proc/sys/net; xq-tun's entries come and go with the TUN
        self.start_limited = False      # systemd refuses to start the unit until reset-failed
        self.rule_delete_error = None   # (returncode, stderr): ip rule del fails and the rule stays
        self.route_delete_error = None  # (returncode, stderr): ip route del fails and the route stays
        self.load_error = None          # stderr of an nft -f that fails after its --check passed
        self.no_ipv6 = False            # booted with ipv6.disable=1: ip has no IPv6 family at all
        self.table = ''                 # nft --stateless listing of inet xq_proxy
        self.foreign_rules = []         # other tables' rules in nft -j list ruleset
        self.zone_entries = []          # conntrack entries in zone 20262
        self.zone_list_error = None
        self.delete_error = None        # (returncode, stderr) for conntrack -D: it fails and deletes nothing
        # Per conntrack -D, as conntrack-tools before 1.4.8 behave: how many it deletes before it
        # stops at an entry gone since its dump, exiting 1. Once used up, deletes complete.
        self.delete_stops = []
        self.delete_result = None       # (returncode, stderr) a complete delete reports instead of its own
        self.on_delete = None
        self.mapping_list_errors = []   # per listing of the mappings: None (it works) or the stderr it fails with
        self.zone_delete_error = None   # (returncode, stderr) for the other deletes in the zone: nothing goes
        self.listening = {'-t': True, '-u': True}
        self.dns_bind = '127.0.0.1:40'
        self.listener_uid = 999         # the UID the core's sockets have (the unit's User=)
        self.foreign_listeners = []     # ss -e lines of other sockets on port 40
        # {inode: [(pid, name), ...]}: who else holds a socket, as /proc shows it. The core's own
        # sockets are the main process's, while it runs and listens.
        self.holders = {}
        self.proc = None                # the fake /proc, written for each listing of the entry
        self.main_pid = '4242'
        # systemd's SystemState, (returncode, stderr) of a failing show, or what run() raises for it
        # (no answer in time, no systemctl to run).
        self.system_state = 'starting'
        self.on_call = None             # called with each command before it is answered (an interruption)
        self.after_call = None          # called after the command has taken effect in the simulated kernel
        # The core unit as systemd has loaded it, property by property (one value per command it holds),
        # or (returncode, stderr) of a failing show.
        self.unit = {'AmbientCapabilities': CORE_CAPS, 'CapabilityBoundingSet': CORE_CAPS, 'NeedDaemonReload': 'no',
                     'ExecStartPreEx': [HOOK.format('prepare', 'privileged')],
                     'ExecStartPostEx': [HOOK.format('attach', 'privileged')]}
        self.unit_show_error = None
        self.core_active_state = None   # None -> 'active'/'running' while self.core else 'inactive'/'dead'; or (state, substate)
        self.core_state_error = None    # (returncode, stderr) when querying xq-proxy.service ActiveState fails
        boot_fragment = str((Path(unit_dir) if unit_dir else Path('/etc/systemd/system')) / 'xq-proxy-boot.service')
        self.boot_unit = {'LoadState': 'loaded', 'UnitFileState': 'enabled',
                          'FragmentPath': boot_fragment,
                          'DropInPaths': '', 'NeedDaemonReload': 'no'}
        self.boot_show_error = None
        self.argv = []                  # every command as the controller gave it, before the short names
        self.timeouts = []              # (command, timeout) of every command given a timeout of its own
        # The starts of the core unit: the InvocationID of the last one ('' before the first), and the
        # path of its ConditionPathExists=, without which a start is skipped.
        self.starts = 1
        self.invocation = invocation(self.starts)
        self.invocation_error = None    # (returncode, stderr) of a show of the InvocationID that fails
        self.condition = None
        self.on_prepare = None          # systemd ExecStartPre=+xq-proxyctl prepare
        self.on_restart = None          # systemd ExecStartPost=+xq-proxyctl attach
        self.on_stop = None
        # Devices other than the TUN; a rule whose iif names none of them is listed as detached.
        self.devices = {'lo', 'eth0'}
        self.other_addresses = []       # ip -j -4 address show entries of further devices
        self.main_routes = [{'dst':'default','gateway':'172.21.32.1','dev':'eth0'},
                            {'dst':'172.21.32.0/20','dev':'eth0'}]
        # The Windows Karing SOCKS5 port, as the controller's handshake probe sees it.
        self.karing_connect_error = None    # raised by connect(), e.g. ConnectionRefusedError
        # Reply to the greeting: bytes, a list of the pieces it arrives in, or an exception raised by recv().
        self.karing_reply = b'\x05\x00'
        # What the DoH path probe (DOH_PROBE) meets after the greeting: Karing's reply to its CONNECT (bytes,
        # or an exception raised by recv()), what the TLS handshake raises (None: it succeeds), and the
        # HTTP reply to its query (None: a DNS answer to it; a callable of the query; bytes).
        self.connect_reply = b'\x05\x00\x00\x01' + bytes(4) + b'\x01\xbb'
        self.tls_error = None
        self.doh_reply = None
        self.probe_clock = None         # time as the probes see it (a test's Clock); None: this process's own
        self.runuser_error = None       # (returncode, stderr): runuser fails before the probe runs
        self.handshakes = []            # one record per executed probe
        self.on_handshake = None
        self.core_check_error = None    # stderr of a failing sing-box check
        self.checked = []               # (path, text) of every configuration given to sing-box check
        self.on_core_check = None
        # Kept as ip -N -j lists them (kernel_rule()), in the kernel's order.
        self.rules4, self.rules6 = copy.deepcopy(RULES4), copy.deepcopy(RULES6)
        self.routes4 = [dict(TUN_ROUTE), dict(BLACKHOLE_ROUTE)]
        self.routes6 = [dict(UNREACHABLE_ROUTE)]
        self.tables_error = None        # (returncode, stderr) of nft -j list tables
        self.foreign_tables = []        # other tables nft -j list tables shows: (family, name)
        self.foreign_links = []         # further devices ip -j link show lists, by name
        # The device of a route in a table someone else's rule leads to: {table: device}.
        self.foreign_route_devices = {}
        self.route_get_error = None     # (returncode, stderr) of every ip route get

    def forget_routes(self):
        """Without any command: no rule at a reserved priority and an empty table 20260."""
        self.rules4 = [r for r in self.rules4 if r.get('priority') not in RESERVED4]
        self.rules6 = [r for r in self.rules6 if r.get('priority') not in RESERVED6]
        self.routes4 = []
        self.routes6 = []

    def tun_gone(self):
        """The core's TUN disappears, and the kernel drops its route and its sysctl directory."""
        self.link_up = False
        self.routes4 = [route for route in self.routes4 if route.get('dev') != 'xq-tun']
        if self.sysctl:
            shutil.rmtree(self.sysctl/'ipv6'/'conf'/'xq-tun', ignore_errors=True)

    def tun_created(self):
        """A new core's new TUN: no route through it yet, and IPv6 enabled as on any new device."""
        self.tun_gone()
        self.link_up = True
        if self.sysctl:
            switch = self.sysctl/'ipv6'/'conf'/'xq-tun'/'disable_ipv6'
            switch.parent.mkdir(parents=True, exist_ok=True)
            switch.write_text('0\n')

    def clear(self):
        self.core = self.guard = False
        self.tun_gone()
        self.table = ''
        self.forget_routes()
        self.calls.clear()
        self.loads.clear()

    def listed_rules(self, family):
        """ip -N -j rule show: as the kernel keeps them, a rule whose input device does not exist
        detached (how ip prints a rule whose device is gone)."""
        present = self.devices | ({'xq-tun'} if self.link_up else set())
        listed = []
        for rule in copy.deepcopy(self.rules4 if family == '-4' else self.rules6):
            shown = {}
            for key, value in rule.items():
                shown[key] = value
                if key == 'iif' and value not in present:
                    shown['iif_detached'] = None
            listed.append(shown)
        return listed

    def change_rule(self, family, action, words):
        """ip rule add or del as the kernel takes it. add refuses only a rule exactly like one there is,
        and puts the new one behind every rule of its priority; del takes the first rule that what it
        names matches, everything it leaves out a wildcard (observed: OBSERVED_DELETES)."""
        rules = self.rules4 if family == '-4' else self.rules6
        wanted = kernel_rule(family, words)
        if action == 'add':
            if wanted in rules:
                return 2, 'RTNETLINK answers: File exists'
            rules.insert(next((index for index, rule in enumerate(rules) if rule['priority'] > wanted['priority']),
                              len(rules)), wanted)
            return 0, ''
        if self.rule_delete_error:
            return self.rule_delete_error
        for index, rule in enumerate(rules):
            if deleted_by(rule, wanted, family):
                del rules[index]
                return 0, ''
        return 2, 'RTNETLINK answers: No such file or directory'

    def route_dump(self, family):
        """ip -N -j route show table all: every table by number, route types as RTN_* numbers."""
        dump = [dict(route, table='254') for route in self.main_routes] if family == '-4' else []
        for route in (self.routes4 if family == '-4' else self.routes6):
            shown = dict(route, table='20260')
            kind = shown.pop('type', 'unicast')
            if kind != 'unicast':
                shown['type'] = ROUTE_NUMBERS.get(kind, kind)
            if shown.get('scope') == 'link':
                shown['scope'] = '253'
            dump.append(shown)
        return dump

    def change_route(self, family, action, words):
        routes, default_metric = (self.routes4, 0) if family == '-4' else (self.routes6, 1024)
        words, wanted = list(words), {}
        if words[0] in ('blackhole', 'unreachable'):
            wanted['type'] = words.pop(0)
        if words.pop(0) != 'default' or words[-2:] != ['table', '20260']:
            raise AssertionError('Unexpected simulated ip route: ' + repr((family, action, words)))
        words = words[:-2]
        while words:
            key, value = words.pop(0), words.pop(0)
            if key not in ('dev', 'metric'):
                raise AssertionError('Unexpected simulated ip route word: ' + repr(key))
            wanted[key] = int(value) if key == 'metric' else value
        kind = wanted.get('type', 'unicast')
        if action == 'replace':
            if kind == 'unicast' and wanted.get('dev') == 'xq-tun' and not self.link_up:
                return 2, 'Error: Device for nexthop is not up.'
            metric = wanted.get('metric', default_metric)
            # The kernel replaces the route with the same destination and metric, whatever its type.
            routes[:] = [route for route in routes if route.get('metric', default_metric) != metric]
            new = {'unicast': TUN_ROUTE, 'blackhole': BLACKHOLE_ROUTE, 'unreachable': UNREACHABLE_ROUTE}[kind]
            new = dict(new, **({'dev': wanted['dev']} if 'dev' in wanted else {}))
            if metric:
                new['metric'] = metric
            routes.append(new)
            routes.sort(key=lambda route: route.get('metric', default_metric))
            return 0, ''
        if self.route_delete_error:
            return self.route_delete_error
        for index, route in enumerate(routes):
            if (route.get('dst') == 'default'
                    and ('type' not in wanted or route.get('type', 'unicast') == kind)
                    and ('dev' not in wanted or route.get('dev') == wanted['dev'])
                    and ('metric' not in wanted or route.get('metric', default_metric) == wanted['metric'])):
                del routes[index]
                return 0, ''
        return 2, 'RTNETLINK answers: No such process'

    def tun_addresses(self):
        """ip -j -4 address show dev xq-tun, as the core's TUN is at this moment."""
        if self.on_tun_query:
            self.on_tun_query()
        if self.tun_script:
            state = self.tun_script.pop(0)
            self.link_up = state == TUN_READY
        else:
            state = TUN_READY if self.link_up else None
        if state is None:
            return 1, '', 'Device "xq-tun" does not exist.'
        addresses, up = state
        if not addresses:
            return 0, '[]', ''      # ip -4 lists no device without an IPv4 address
        flags = ['POINTOPOINT', 'MULTICAST', 'NOARP'] + (['UP', 'LOWER_UP'] if up else [])
        info = [{'family': 'inet', 'local': address, 'prefixlen': prefix, 'scope': 'global', 'label': 'xq-tun'}
                for address, prefix in addresses]
        return 0, json.dumps([{'ifindex': 7, 'ifname': 'xq-tun', 'flags': flags, 'mtu': 1280,
                               'addr_info': info}]), ''

    def ruleset(self):
        items = [{'metainfo': {'json_schema_version': 1}}, *self.foreign_rules]
        if self.guard:
            # The controller's own table legitimately sets ct zone and ct mark.
            items += [{'table': {'family': 'inet', 'name': 'xq_proxy', 'handle': 9}},
                      {'rule': {'family': 'inet', 'table': 'xq_proxy', 'chain': 'dns_zone_output',
                                'expr': [{'mangle': {'key': {'ct': {'key': 'zone'}}, 'value': 20262}}]}}]
        return json.dumps({'nftables': items})

    def tables(self):
        """nft -j list tables: the guard's table while it is loaded, and anyone else's."""
        items = [{'metainfo': {'version': '1.0.9', 'release_name': 'Old Doc Yak #3', 'json_schema_version': 1}}]
        tables = [('inet', 'xq_proxy')] if self.guard else []
        for handle, (family, name) in enumerate(self.foreign_tables + tables, 3):
            items.append({'table': {'family': family, 'name': name, 'handle': handle}})
        return json.dumps({'nftables': items})

    def route_get(self, destination, words):
        """ip -N -j -4 route get DESTINATION uid N [ipproto P dport D], as the kernel looks it up for
        what N would send: the rules in order (only those for what is sent from lo), then the route
        in the table they lead to (observed on the host, iproute2 6.1: the main table is not named)."""
        if self.route_get_error:
            return (*self.route_get_error[:1], '', self.route_get_error[1])
        options = dict(zip(words[0::2], words[1::2]))
        uid, transport, port = int(options['uid']), options.get('ipproto'), options.get('dport')
        address = ipaddress.IPv4Address(destination)
        for rule in self.listed_rules('-4'):
            if rule.get('iif', 'lo') != 'lo' or 'iif_detached' in rule:
                continue
            if 'ipproto' in rule and rule['ipproto'] != {'udp': 'ipproto-17', 'tcp': 'ipproto-6'}.get(transport):
                continue
            if 'dport' in rule and str(rule['dport']) != port:
                continue
            if 'dst' in rule and address not in ipaddress.ip_network(f"{rule['dst']}/{rule.get('dstlen', 32)}"):
                continue
            if 'uid_start' in rule and not rule['uid_start'] <= uid <= rule['uid_end']:
                continue
            table, found = str(rule.get('table')), None
            if table == '20260':
                if self.link_up and any(route.get('dev') == 'xq-tun' for route in self.routes4):
                    found = 'xq-tun'
                elif any(route.get('type') == 'blackhole' for route in self.routes4):
                    return 2, '', 'RTNETLINK answers: Invalid argument'
            elif table == '254':
                found = next((route['dev'] for route in self.main_routes if route.get('dst') != 'default'
                              and address in ipaddress.ip_network(route['dst'])), None)
                found = found or next((route['dev'] for route in self.main_routes if route.get('dst') == 'default'), None)
            elif table in self.foreign_route_devices:
                found = self.foreign_route_devices[table]
            if found:
                route = {'dst': destination, 'dev': found, **({} if table == '254' else {'table': table}),
                         'prefsrc': '172.30.255.1' if found == 'xq-tun' else '172.21.38.15', 'flags': [], 'uid': uid, 'cache': []}
                return 0, json.dumps([route]), ''
        return 2, '', 'RTNETLINK answers: Network is unreachable'

    def listen(self, line, *holders):
        """Another socket on port 40, as ss -e lists it, held by these (pid, name) processes."""
        self.foreign_listeners.append(line)
        inode = int(re.search(r' ino:(\d+) ', line).group(1))
        self.holders.setdefault(inode, []).extend(holders)

    def socket_holders(self):
        """{inode: [(pid, name), ...]}: the core's listening sockets, then everybody else's."""
        held = {}
        for transport, inode in (('-u', 3668), ('-t', 3666)):
            if self.core and self.listening[transport]:
                held[inode] = [(int(self.main_pid), 'sing-box')]
        for inode, holders in self.holders.items():
            held.setdefault(inode, []).extend(holders)
        return held

    def write_proc(self):
        """The fake /proc as root reads it: every holder's descriptors, and processes that hold none of them."""
        if self.proc is None:
            return
        shutil.rmtree(self.proc, ignore_errors=True)
        processes = {1: ('systemd', ['/dev/null', 'socket:[1]', 'pipe:[77]'])}
        for inode, holders in self.socket_holders().items():
            for pid, name in holders:
                processes.setdefault(pid, (name, []))[1].append(f'socket:[{inode}]')
        for pid, (name, links) in processes.items():
            (self.proc/str(pid)/'fd').mkdir(parents=True)
            (self.proc/str(pid)/'comm').write_text(name + '\n')
            for number, link in enumerate(links, 3):
                os.symlink(link, self.proc/str(pid)/'fd'/str(number))
        (self.proc/'4000').mkdir()                  # gone: no descriptors left to read
        (self.proc/'sys').mkdir()                   # not a process
        os.symlink('1', self.proc/'self')

    def entry_sockets(self, processes=False):
        """ss -H -l -n -e -t -u sport = :40 as root runs it: the core's sockets, then anyone else's.
        With processes (-p), each line names the processes that hold the socket after its peer."""
        own = []
        for netid, transport, state, inode in (('udp', '-u', 'UNCONN 0      0     ', 3668),
                                               ('tcp', '-t', 'LISTEN 0      4096  ', 3666)):
            if self.core and self.listening[transport]:
                uid = f' uid:{self.listener_uid}' if self.listener_uid else ''     # ss leaves out uid 0
                own.append(f'{netid}   {state} {self.dns_bind} 0.0.0.0:*{uid} ino:{inode} sk:1001 '
                           'cgroup:/system.slice/xq-proxy.service <->')
        lines = own + self.foreign_listeners
        if not processes:
            return lines
        held = self.socket_holders()
        def named(line):
            inode = int(re.search(r' ino:(\d+) ', line).group(1))
            users = ','.join(f'("{name}",pid={pid},fd={fd})' for fd, (pid, name) in enumerate(held.get(inode, []), 9))
            head, tail = re.match(r'(\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+)(.*)', line).groups()
            return head + (f' users:({users})' if users else '') + tail
        return [named(line) for line in lines]

    def socks_probe(self, source):
        """Execute the controller's handshake probe (SOCKS_PROBE), or its DoH path probe (DOH_PROBE),
        against the simulated Karing port.

        The probe is the Python source the controller hands to runuser. It runs here in
        this process with stand-ins for what it imports, so no socket is opened: Karing
        answers the greeting (karing_reply), the CONNECT (connect_reply), the TLS handshake
        (tls_error) and the DoH query (doh_reply) as the kernel's attributes say.
        """
        attempt = {}
        self.handshakes.append(attempt)
        kernel = self
        replies = kernel.karing_reply
        pending = [replies] if isinstance(replies, BaseException) else (
            [bytes(piece) for piece in replies] if isinstance(replies, list) else [bytes(replies)])

        class Connection:
            def settimeout(self, value):
                attempt.setdefault('timeouts', []).append(value)
                attempt['timeout'] = value

            def sendall(self, data):
                if 'greeting' not in attempt:
                    attempt['greeting'] = data
                else:
                    attempt['connect'] = data
                    reply = kernel.connect_reply
                    pending.append(reply if isinstance(reply, BaseException) else bytes(reply))

            def recv(self, size):
                while pending and pending[0] == b'':
                    pending.pop(0)
                if not pending:
                    return b''
                if isinstance(pending[0], BaseException):
                    raise pending[0]
                piece, pending[0] = pending[0][:size], pending[0][size:]
                return piece

            def close(self):
                attempt['closed'] = True

        class Stream:
            """The TLS stream to the DoH server: one HTTP/1.0 request, one reply, then the end."""
            reply = b''

            def settimeout(self, value):
                attempt.setdefault('timeouts', []).append(value)

            def sendall(self, data):
                attempt['request'] = data
                # As sing-box sends DoH, and the server that takes nothing else (2026-12-09, item 22):
                # POST of the DNS message; anything else is answered 405.
                head, _, query = data.partition(b'\r\n\r\n')
                lines = head.split(b'\r\n')
                fields = dict(line.split(b': ', 1) for line in lines[1:] if b': ' in line)
                if (lines[0] != b'POST /dns-query HTTP/1.0' or fields.get(b'Content-Type') != b'application/dns-message'
                        or fields.get(b'Content-Length') != str(len(query)).encode() or len(query) < 12):
                    self.reply = b'HTTP/1.1 405 Method Not Allowed\r\nAllow: POST\r\n\r\n'
                    return
                given = kernel.doh_reply
                if given is None:
                    answer = query[:2] + struct.pack('!HHHHH', 0x8180, 1, 1, 0, 0) + query[12:]
                    answer += b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x01\x2c\x00\x04\x60\x07\x80\xc6'
                    given = b'HTTP/1.1 200 OK\r\nContent-Type: application/dns-message\r\n\r\n' + answer
                elif callable(given):
                    given = given(query)
                self.reply = given

            def recv(self, size):
                piece, self.reply = self.reply[:size], self.reply[size:]
                return piece

            def close(self):
                attempt['tls_closed'] = True

        class Context:
            def wrap_socket(self, connection, server_hostname=None):
                attempt['server_hostname'] = server_hostname
                leftover = b''.join(part for part in pending if isinstance(part, bytes))
                if leftover:
                    raise ssl.SSLError(1, 'unread SOCKS5 reply bytes before TLS: ' + leftover.hex())
                if kernel.tls_error:
                    raise kernel.tls_error
                return Stream()

        def create_connection(address, timeout=None):
            attempt.update(address=address, connect_timeout=timeout)
            if kernel.karing_connect_error:
                raise kernel.karing_connect_error
            return Connection()

        stderr = io.StringIO()
        modules = {'socket': SimpleNamespace(create_connection=create_connection, inet_aton=socket.inet_aton),
                   'sys': SimpleNamespace(stderr=stderr, exit=sys.exit)}
        if source.startswith('import os, socket, ssl, struct, sys, time\n'):
            attempt['doh'] = True
            modules.update(struct=struct, time=kernel.probe_clock or time, os=SimpleNamespace(urandom=os.urandom),
                           ssl=SimpleNamespace(create_default_context=Context, SSLEOFError=ssl.SSLEOFError,
                                               SSLError=ssl.SSLError))

        def importer(name, *args, **kwargs):
            if name not in modules:
                raise AssertionError('handshake probe imported ' + name)
            return modules[name]

        scope = {'__name__': '__main__', '__builtins__': {**vars(builtins), '__import__': importer}}
        try:
            exec(compile(source, '<string>', 'exec'), scope)
        except SystemExit as exit_request:
            status = exit_request.code
            if status is None or isinstance(status, int):
                return status or 0, stderr.getvalue()
            return 1, stderr.getvalue() + str(status) + '\n'
        except Exception as exc:
            # What "python3 -c" prints for an uncaught exception, then exit status 1.
            return 1, stderr.getvalue() + ''.join(
                traceback.format_exception(type(exc), exc, exc.__traceback__.tb_next))
        return 0, stderr.getvalue()

    def new_start(self):
        """systemd begins a start of the core unit: the unit's InvocationID, and the start's $INVOCATION_ID."""
        self.starts += 1
        self.invocation = invocation(self.starts)
        return self.invocation

    def restart(self):
        """systemctl restart xq-proxy.service as systemd runs it: the core stops; then, unless the unit's
        condition fails (systemctl exits 0 all the same, and the unit keeps the InvocationID of its last
        start), a new start with its own $INVOCATION_ID: prepare (ExecStartPre=+), a new core process with
        a new TUN, then attach (ExecStartPost=+). A hook that fails fails the start, and the core stops."""
        self.core = False
        self.tun_gone()
        if self.condition is not None and not self.condition.exists():
            return 0, ''
        with mock.patch.dict(os.environ, {'INVOCATION_ID': self.new_start()}):
            try:
                if self.on_prepare:
                    self.on_prepare()
                self.core = True
                self.main_pid = str(int(self.main_pid) + 1)
                self.tun_created()
                if self.on_restart:
                    self.on_restart()
            except RuntimeError:
                # Real systemd reports only a generic job failure for a failed ExecStartPre or
                # ExecStartPost; the hook's own reason reaches the journal, not systemctl's stderr.
                self.core = False
                self.tun_gone()
                return 1, ('Job for xq-proxy.service failed because the control process exited with error code.\n'
                           'See "systemctl status xq-proxy.service" and "journalctl -xeu xq-proxy.service" for details.')
        return 0, ''

    def addresses(self):
        """ip -j -4 address show: every device with an IPv4 address, as ip 6.1 prints it."""
        def device(index, name, flags, *addresses):
            return {'ifindex': index, 'ifname': name, 'flags': flags, 'mtu': 1500, 'addr_info': [
                {'family': 'inet', 'local': local, 'prefixlen': prefix, 'scope': scope, 'label': name,
                 'valid_life_time': 4294967295, 'preferred_life_time': 4294967295}
                for local, prefix, scope in addresses]}
        links = [device(1, 'lo', ['LOOPBACK', 'UP', 'LOWER_UP'], ('127.0.0.1', 8, 'host'),
                        ('10.255.255.254', 32, 'global')),
                 device(2, 'eth0', ['BROADCAST', 'MULTICAST', 'UP', 'LOWER_UP'], ('172.21.38.15', 20, 'global'))]
        if self.link_up:
            links.append(device(7, 'xq-tun', ['POINTOPOINT', 'MULTICAST', 'NOARP', 'UP', 'LOWER_UP'],
                                ('172.30.255.1', 30, 'global')))
        return links + self.other_addresses

    def run(self, args, *, check=True, data=None, timeout=None):
        self.argv.append(tuple(args))
        if not os.path.isabs(args[0]) or args[0] in TOOLS.values():
            raise AssertionError('command by a bare name, as PATH would find it: ' + repr(args))
        a = (TOOLS.get(args[0], args[0]), *args[1:])
        if self.on_call:
            self.on_call(a, data)
        self.calls.append(a)
        if timeout is not None:
            self.timeouts.append((a, timeout))
        code, stdout, stderr = 0, '', ''
        if self.no_ipv6 and a[:1] == ('ip',) and '-6' in a:
            code, stderr = 2, 'RTNETLINK answers: Address family not supported by protocol'
        elif a == ('systemctl','is-active','--quiet','xq-proxy.service'):
            if self.core_state_error:
                code, stderr = self.core_state_error
            elif self.core_active_state is not None:
                code = 0 if self.core_active_state[0] == 'active' else 3
            else:
                code = 0 if self.core else 3
        elif a in (CORE_STATE_SHOW, QUICK_CORE_SHOW):
            if self.core_state_error:
                code, stderr = self.core_state_error
            else:
                active, sub = self.core_active_state or (('active', 'running') if self.core else ('inactive', 'dead'))
                stdout = f'ActiveState={active}\nSubState={sub}\n'
                if a == QUICK_CORE_SHOW:
                    stdout += f'MainPID={self.main_pid if active == "active" else "0"}\n'
        elif a == BOOT_UNIT_SHOW:
            if self.boot_show_error:
                code, stderr = self.boot_show_error
            else:
                stdout = ''.join(f'{key}={value}\n' for key, value in self.boot_unit.items())
        elif a == ('systemctl','stop','xq-proxy.service'):
            if self.on_stop:
                self.on_stop()
            self.core = False
            self.tun_gone()
        elif a == ('systemctl','stop','xq-proxy-boot.service'):
            # Answered as systemd would; what the controller before 2026-11-27 did on every OFF.
            pass
        elif a == SYSTEM_STATE:
            if isinstance(self.system_state, BaseException):
                raise self.system_state
            if isinstance(self.system_state, tuple):
                code, stderr = self.system_state
            else:
                stdout = self.system_state + '\n'
        elif a == ('systemctl','reset-failed','xq-proxy.service'):
            self.start_limited = False
        elif a == RESTART:
            if self.start_limited:
                code, stderr = 1, START_LIMIT_HIT
            else:
                code, stderr = self.restart()
        elif a == ('systemctl','show','--property=MainPID','--value','xq-proxy.service'):
            stdout = (self.main_pid if self.core else '0') + '\n'
        elif a == INVOCATION_SHOW:
            if self.invocation_error:
                code, stderr = self.invocation_error
            else:
                stdout = self.invocation + '\n'
        elif a == UNIT_SHOW:
            if self.unit_show_error:
                code, stderr = self.unit_show_error
            else:
                stdout = ''.join(f'{key}={value}\n' for key, values in self.unit.items()
                                 for value in ([values] if isinstance(values, str) else values))
        elif a == ('nft','list','table','inet','xq_proxy'):
            code = 0 if self.guard else 1
        elif a == ('nft','-j','list','tables'):
            if self.tables_error:
                code, stderr = self.tables_error
            else:
                stdout = self.tables() + '\n'
        elif a == ('nft','--stateless','list','table','inet','xq_proxy'):
            code, stdout = (0, self.table) if self.guard else (1, '')
        elif a in (('nft','--check','-f','-'), ('nft','-f','-')):
            text = data or ''
            body = text[len(DELETE_TABLE):] if text.startswith(DELETE_TABLE) else text
            if text.startswith(DELETE_TABLE) and not self.guard:
                code, stderr = 1, 'Error: No such file or directory'
            elif not body.startswith('table inet xq_proxy {') or body.count('{') != body.count('}'):
                code, stderr = 1, 'Error: syntax error'
            elif a[1] == '-f' and self.load_error:
                code, stderr = 1, self.load_error
            elif a[1] == '-f':
                self.loads.append(body)
                self.guard, self.table = True, body
        elif a == ('nft','delete','table','inet','xq_proxy'):
            if not self.guard:
                code, stderr = 1, 'Error: No such file or directory'
            self.guard, self.table = False, ''
        elif a == ('nft','delete','chain','inet','xq_proxy','dns_nat_output'):
            # As nft 1.0.9 on kernel 6.18: a base chain goes with its rules; an absent one is an error.
            if not self.guard or 'dns_nat_output' not in chains(self.table):
                code, stderr = 1, 'Error: Could not process rule: No such file or directory'
            else:
                kept, skipping = [], False
                for line in self.table.splitlines(True):
                    if line.strip().startswith('chain dns_nat_output {'):
                        skipping = True
                    if not skipping:
                        kept.append(line)
                    elif line.strip() == '}':
                        skipping = False
                self.table = ''.join(kept)
        elif a == ('nft','-j','list','ruleset'):
            stdout = self.ruleset()
        elif a == (self.conntrack,'-L','-f','ipv4','--zone','20262'):
            if self.zone_list_error:
                code, stderr = 1, self.zone_list_error
            else:
                stdout = ''.join(entry+'\n' for entry in self.zone_entries)
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(self.zone_entries)} flow entries have been shown.\n'
        elif a == (self.conntrack, *CONNTRACK_MAPPINGS):
            failure = self.mapping_list_errors.pop(0) if self.mapping_list_errors else None
            if self.zone_list_error or failure:
                code, stderr = 1, self.zone_list_error or failure
            else:
                owned = [entry for entry in self.zone_entries if marked(entry)]
                stdout = ''.join(entry+'\n' for entry in owned)
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(owned)} flow entries have been shown.\n'
        elif a == (self.conntrack, *CONNTRACK_DELETE):
            owned = [entry for entry in self.zone_entries if marked(entry)]
            if self.delete_error:
                code, stderr = self.delete_error
            elif self.delete_stops:
                for entry in owned[:self.delete_stops.pop(0)]:
                    self.zone_entries.remove(entry)
                code, stderr = 1, DELETE_STOPPED + '\n'
            else:
                self.zone_entries = [entry for entry in self.zone_entries if not marked(entry)]
                # conntrack-tools exits 1 when nothing matched.
                code = 0 if owned else 1
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(owned)} flow entries have been deleted.\n'
                code, stderr = self.delete_result or (code, stderr)
            if self.on_delete:
                self.on_delete()
        elif a[:6] == (self.conntrack, '-D', '-f', 'ipv4', '--zone', '20262'):
            # The other deletes in the zone: every flow of the core mark, or one flow by its original tuple.
            words = a[6:]
            if words == CORE_MARK_DELETE[5:]:
                gone = [entry for entry in self.zone_entries if marked(entry, CORE_MARK)]
            elif len(words) == 10 and words[0::2] == ('-p', '-s', '-d', '--sport', '--dport'):
                gone = [entry for entry in self.zone_entries if original_tuple(entry) == words[1::2]]
            else:
                raise AssertionError('Unexpected simulated conntrack delete: ' + repr(a))
            if self.zone_delete_error:
                code, stderr = self.zone_delete_error
            else:
                self.zone_entries = [entry for entry in self.zone_entries if entry not in gone]
                code = 0 if gone else 1
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(gone)} flow entries have been deleted.\n'
        elif a in (SS_ENTRY, SS_WITH_PROCESSES):
            # What root reads in /proc, at the moment ss lists the sockets.
            self.write_proc()
            stdout = ''.join(line+'\n' for line in self.entry_sockets(processes=a == SS_WITH_PROCESSES))
        elif a in (('ip','-N','-j','-4','rule','show'), ('ip','-N','-j','-6','rule','show')):
            stdout = json.dumps(self.listed_rules(a[3]), separators=(',', ':')) + '\n'
        elif a[:3] in (('ip','-4','rule'), ('ip','-6','rule')) and a[3:4] in (('add',), ('del',)):
            code, stderr = self.change_rule(a[1], a[3], a[4:])
        elif a in (('ip','-N','-j','-4','route','show','table','all'),
                   ('ip','-N','-j','-6','route','show','table','all')):
            stdout = json.dumps(self.route_dump(a[3]))
        elif a[:3] in (('ip','-4','route'), ('ip','-6','route')) and a[3:4] in (('replace',), ('del',)):
            code, stderr = self.change_route(a[1], a[3], a[4:])
        elif a == ('ip','-j','-4','route','show','table','main'):
            stdout = json.dumps(self.main_routes)
        elif a == ('ip','-j','-4','route','show','table','main','default'):
            stdout = json.dumps([route for route in self.main_routes if route.get('dst') == 'default'])
        elif a == ('ip','-j','link','show','xq-tun'):
            stdout = json.dumps([{'flags':['UP']}]) if self.link_up else '[]'
        elif a == ('ip','-j','link','show'):
            names = sorted(self.devices) + (['xq-tun'] if self.link_up else []) + self.foreign_links
            stdout = json.dumps([{'ifindex': index, 'ifname': name, 'flags': ['UP']} for index, name in enumerate(names, 1)])
        elif a[:6] == ('ip','-N','-j','-4','route','get') and len(a) >= 9 and a[7] == 'uid':
            code, stdout, stderr = self.route_get(a[6], a[7:])
        elif a == ('ip','-j','-4','address','show','dev','xq-tun'):
            code, stdout, stderr = self.tun_addresses()
        elif a == ('ip','-j','-4','address','show'):
            stdout = json.dumps(self.addresses(), separators=(',', ':')) + '\n'
        elif a == ('ip','-j','-4','addr','show','dev','eth0'):
            stdout = json.dumps([{'addr_info':[{'family':'inet','local':'172.21.38.15'}]}])
        elif a[:3] == (self.core_path,'check','-c') and len(a) == 4:
            self.checked.append((a[3], Path(a[3]).read_text()))
            if self.on_core_check:
                self.on_core_check()
            if self.core_check_error:
                code, stderr = 1, self.core_check_error.format(a[3])
        elif a[:7] == ('runuser','-u','xq-proxy','--','/usr/bin/python3','-I','-c') and len(a) == 8:
            if self.on_handshake:
                self.on_handshake()
            code, stderr = self.runuser_error or self.socks_probe(a[7])
        else:
            raise AssertionError('Unexpected simulated command; no process was run: '+repr(a))
        if self.after_call:
            self.after_call(a, data)
        if check and code:
            # As the controller's run() says it: the command as given, by its absolute path.
            raise RuntimeError(' '.join(args) + ': ' + stderr.strip())
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xq-dns-offline-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.proc_root = tempfile.TemporaryDirectory(prefix='xq-dns-offline-proc-')
        self.addCleanup(self.proc_root.cleanup)
        mod = runpy.run_path(str(CONTROLLER), run_name='offline_controller_test')
        self.g = mod['on'].__globals__
        # Unpatched functions and globals: run directly or restored by reset().
        self.original = {name: mod[name] for name in ('prepare', 'attach', 'dns_probe', 'status', 'gateway',
                                                      'preflight', 'guard_text', 'run', 'main',
                                                      'INSTALLED', 'os', 'load', 'locked')}
        # $INVOCATION_ID only where the fake systemd gives it (FakeKernel.restart(), self.attach()), never
        # the one of a unit that may run these tests.
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('INVOCATION_ID', None)
        self.state_dir = self.root/'state'
        self.state_dir.mkdir()
        self.resolv = self.root/'etc'/'resolv.conf'
        self.resolv.parent.mkdir()
        self.wsl = self.root/'wsl'/'resolv.conf'
        self.wsl.parent.mkdir()
        self.runtime = self.root/'runtime-enabled'
        self.enabled = self.state_dir/'enabled'
        self.statefile = self.state_dir/'state.json'
        self.config = self.root/'config'/'sing-box.json'
        self.config.parent.mkdir()
        self.core_binary = self.root/'bin'/'sing-box'
        self.core_binary.parent.mkdir()
        self.conntrack = self.root/'bin'/'conntrack'
        self.good = {'kind':'symlink','target':str(self.wsl)}
        self.managed = (self.g['DNS_HEADER']+'\nnameserver 172.30.255.2\noptions timeout:2 attempts:2\n').encode()
        self.reset()

    def reset(self):
        """Build a healthy ON installation as a completed ON and attach leave it."""
        for path in (self.resolv, self.enabled, self.runtime, self.statefile, self.config):
            if path.is_dir() and not path.is_symlink():
                path.rmdir()        # a test made it one
            elif os.path.lexists(path):
                path.unlink()
        self.config.parent.mkdir(exist_ok=True)
        self.wsl.write_text('nameserver 10.255.255.254\n')
        # WSL owns resolv.conf: a link to its generated file (DNS tunneling address on lo).
        self.resolv.symlink_to(self.wsl)
        self.core_binary.write_bytes(b'simulated sing-box 1.14.4\n')
        # Present and executable for the controller's checks; the fake kernel never runs it.
        self.conntrack.write_text('#!/bin/sh\nexit 99\n')
        self.conntrack.chmod(0o755)
        # /proc/sys/net as an attached ON leaves it: the distribution's rp_filter defaults
        # (all=2, eth0=0, as on the host) and IPv6 off on the TUN alone.
        self.sysctl = self.root/'sysctl'
        shutil.rmtree(self.sysctl, ignore_errors=True)
        for name, value in (('ipv4/conf/all/rp_filter', '2'), ('ipv4/conf/default/rp_filter', '2'),
                            ('ipv4/ip_unprivileged_port_start', '1024'), ('ipv4/ip_forward', '0'),
                            ('ipv4/conf/eth0/rp_filter', '0'), ('ipv6/conf/all/disable_ipv6', '0'),
                            ('ipv6/conf/eth0/disable_ipv6', '0'), ('ipv6/conf/xq-tun/disable_ipv6', '1')):
            (self.sysctl/name).parent.mkdir(parents=True, exist_ok=True)
            (self.sysctl/name).write_text(value + '\n')
        self.unit_dir = Path(self.proc_root.name)/'units'
        shutil.rmtree(self.unit_dir, ignore_errors=True)
        self.unit_dir.mkdir(parents=True)
        for name in ('xq-proxy.service', 'xq-proxy-boot.service'):
            (self.unit_dir/name).write_text('[Unit]\n')
        self.kernel = FakeKernel(str(self.conntrack), str(self.core_binary), self.sysctl, unit_dir=self.unit_dir)
        # The processes and their descriptors, as root reads them in /proc: the fake kernel's,
        # outside the sandbox that world() compares.
        self.kernel.proc = Path(self.proc_root.name)/'proc'
        self.syslog = FakeSyslog()
        self.probe_result, self.probes, self.sleeps = PROBE_OK, [], []
        # Every path the controller uses is one of the temporary ones injected below. The lock
        # directory is the test user's, as it is root's in /run, and holds the core start record.
        self.lock_dir = self.root/'run-xq-proxyctl'
        self.record = self.lock_dir/'core.json'
        if os.path.isdir(self.lock_dir) and not os.path.islink(self.lock_dir):
            shutil.rmtree(self.lock_dir)
        elif os.path.lexists(self.lock_dir):
            os.unlink(self.lock_dir)        # a test made it a link or a file
        # PID 1 and the network namespaces as /proc shows them (host_fault()): systemd, and this
        # controller in its network namespace.
        self.host = Path(self.proc_root.name)/'host'
        shutil.rmtree(self.host, ignore_errors=True)
        (self.host/'1'/'ns').mkdir(parents=True)
        (self.host/'1'/'comm').write_text('systemd\n')
        (self.host/'1'/'ns'/'net').write_text('')
        (self.host/'self-net').symlink_to(self.host/'1'/'ns'/'net')
        # gateway() and the SOCKS5 preflight are the controller's own: the fake kernel
        # answers their commands and runs the handshake probe against a simulated port.
        self.g.update(STATE=self.state_dir, ENABLED=self.enabled, STATEFILE=self.statefile,
                      RESOLV=self.resolv, WSL_RESOLV=self.wsl, CONF=self.config,
                      CORE=self.core_binary, CONNTRACK=str(self.conntrack), SYSCTL=self.sysctl,
                      PROC=self.kernel.proc, NETNS=self.host/'self-net', PID1=self.host/'1',
                      RUNTIME=self.runtime, LOCK_DIR=self.lock_dir, LOCK_OWNER=os.getuid(),
                      UNIT_DIR=self.unit_dir, INSTALLED=self.original['INSTALLED'],
                      os=self.original['os'], load=self.original['load'], locked=self.original['locked'],
                      run=self.kernel.run, main=self.original['main'],
                      gateway=self.original['gateway'], preflight=self.original['preflight'],
                      pwd=SimpleNamespace(getpwnam=lambda _:SimpleNamespace(pw_uid=999)),
                      guard_text=self.original['guard_text'],
                      status=self.original['status'], dns_probe=self.fake_probe, syslog=self.syslog,
                      time=SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=self.sleeps.append,
                                           strftime=time.strftime, gmtime=time.gmtime),
                      socket=PureSocket('socket'), subprocess=PureSubprocess('subprocess'),
                      # The installed files, as status checks who may write them: none here, but in the
                      # tests of that check (deployment tree of their own, below DEPLOY_ROOT).
                      DEPLOYED=(), DEPLOY_ROOT=self.root)
        # systemd runs ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare before each start of the core,
        # and ExecStartPost=+/usr/local/sbin/xq-proxyctl attach after it, unless there is no ON marker.
        self.kernel.on_prepare = self.original['prepare']
        self.kernel.on_restart = self.original['attach']
        self.kernel.condition = self.enabled
        self.state = {'phase':'active','host':'172.21.32.1','interface':'eth0',
                      'uid':999,'port':4066,'resolver_before':self.good,'activated_at':1.0}
        self.kernel.table = self.g['guard_text'](self.state)
        self.config.write_text(json.dumps(self.g['config'](self.state), indent=2) + '\n')
        # The entry its mappings lead to is recorded by the full guard's load.
        self.state.update(guard_digest=sha256(self.kernel.table), dns_active=True,
                          dns_zone=20262, dns_mark=DNS_MARK, dns_port=40)
        # What install_guard records beside the digest: this version's text bound to that listing.
        self.state['guard_source'] = sha256(self.kernel.table + self.state['guard_digest'])
        self.enabled.write_text('on\n')
        self.runtime.write_text('on\n')
        self.save(self.state)
        # The start the core runs in, as prepare recorded it and attach confirmed it.
        self.lock_dir.mkdir()
        self.lock_dir.chmod(0o700)
        self.write_record()

    def write_record(self, **values):
        """The core start record as prepare and attach write it: for the start systemd runs now, of the
        configuration and binary on disk, confirmed; values change any of it."""
        record = {'invocation': self.kernel.invocation, 'config_digest': sha256(self.config.read_bytes()),
                  'core_digest': sha256(self.core_binary.read_bytes()), 'loaded': True, **values}
        self.record.write_text(json.dumps(record, indent=2) + '\n')
        self.record.chmod(0o600)

    def read_record(self):
        return json.loads(self.record.read_text())

    def replace_rule(self, family, priority, *rules):
        """In place of this feature's rule at priority: rules, without any command."""
        listed = self.kernel.rules4 if family == '-4' else self.kernel.rules6
        index = [rule['priority'] for rule in listed].index(priority)
        listed[index:index + 1] = rules

    def drop_rule(self, family, priority):
        self.replace_rule(family, priority)

    def add_rules(self, family, *rules):
        """Rules someone else added, where the kernel puts them: behind every rule of their priority."""
        listed = self.kernel.rules4 if family == '-4' else self.kernel.rules6
        for rule in rules:
            listed.insert(next((index for index, other in enumerate(listed) if other['priority'] > rule['priority']),
                               len(listed)), dict(rule))

    def started(self):
        """systemd starts the core again on its own (Restart=on-failure): a new start, prepare as its
        ExecStartPre=+, and a new core process with a new TUN; attach (self.attach()) is still to come."""
        with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.new_start()}):
            self.original['prepare']()
        self.kernel.core = True
        self.kernel.main_pid = str(int(self.kernel.main_pid) + 1)
        self.kernel.tun_created()

    def attach(self):
        """attach as ExecStartPost=+ runs it: with the $INVOCATION_ID of the start systemd runs."""
        with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.invocation}):
            return self.original['attach']()

    def save(self, value):
        self.statefile.write_text(json.dumps(value))

    def load_state(self):
        return json.loads(self.statefile.read_text())

    def patch_state(self, **values):
        self.state.update(values)
        self.save(self.state)

    def set_resolver(self, data, mode=0o644):
        """Replace resolv.conf with a regular file, as WSL or a user may do."""
        if os.path.lexists(self.resolv):
            self.resolv.unlink()
        self.resolv.write_bytes(data)
        self.resolv.chmod(mode)

    def resolver_identity(self):
        if not os.path.lexists(self.resolv):
            return None
        info = os.lstat(self.resolv)
        content = os.readlink(self.resolv) if stat.S_ISLNK(info.st_mode) else self.resolv.read_bytes()
        return (info.st_ino, info.st_mtime_ns, info.st_mode, content,
                self.wsl.read_bytes() if self.wsl.exists() else None)

    def fake_probe(self, timeout=4):
        self.probes.append(timeout)
        return self.probe_result

    def conntrack_calls(self):
        return [call for call in self.kernel.calls if call[:1] == (str(self.conntrack),)]

    def file_snapshot(self, data=b'nameserver 9.9.9.9\n', mode=0o640):
        return {'kind':'file','mode':mode,'data':base64.b64encode(data).decode()}

    def capture(self, name, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = self.g[name](*args, **kwargs)
        return result, out.getvalue()

    def make_off(self):
        """A clean OFF, as a completed OFF leaves it: nothing of this feature remains."""
        self.enabled.unlink(missing_ok=True)
        self.runtime.unlink(missing_ok=True)
        self.record.unlink(missing_ok=True)
        self.kernel.clear()
        self.state.update(phase='off', dns_active=False)
        self.save(self.state)

    def fresh_install(self):
        """A clean OFF as the installer leaves it: no saved state, no generated configuration."""
        self.make_off()
        self.statefile.unlink()
        self.config.unlink()

    def obsolete_baseline(self, baseline=None, fallback=None):
        """A valid, unmanaged resolver beside a saved baseline and a WSL fallback that are unusable."""
        self.set_resolver(b'# static resolver kept by the user\nnameserver 10.255.255.254\n')
        self.patch_state(resolver_before=baseline or {'kind':'symlink','target':str(self.wsl)})
        if fallback is None:
            self.wsl.unlink()       # WSL no longer generates /mnt/wsl/resolv.conf
        else:
            self.wsl.write_bytes(fallback)

    def switch_state(self):
        """What ON and OFF manage: markers, state, guard, core and the record of its start, routes,
        configuration, resolver."""
        return (self.resolver_identity(),
                self.statefile.read_bytes() if self.statefile.exists() else None,
                self.enabled.exists(), self.runtime.exists(),
                self.kernel.guard, self.kernel.table, self.kernel.core, self.kernel.link_up,
                self.kernel.invocation, self.record.read_bytes() if self.record.exists() else None,
                copy.deepcopy(self.kernel.rules4), copy.deepcopy(self.kernel.rules6),
                copy.deepcopy(self.kernel.routes4), copy.deepcopy(self.kernel.routes6),
                self.config.read_bytes() if self.config.exists() else None)

    def world(self):
        """switch_state plus every file of the sandbox, so stray temporary files show up too."""
        return (self.switch_state(),
                sorted(str(path.relative_to(self.root)) for path in self.root.rglob('*')))

    def mutations(self):
        """Simulated commands that change kernel or service state; queries and dry runs do not."""
        def read_only(call):
            head, rest = call[0], call[1:]
            if head == 'ip':
                return 'show' in rest or 'get' in rest
            if head == 'nft':
                return rest in (('list','table','inet','xq_proxy'), ('--stateless','list','table','inet','xq_proxy'),
                                ('-j','list','ruleset'), ('-j','list','tables'), ('--check','-f','-'))
            if head == 'systemctl':
                return rest[0] in ('is-active', 'show')
            if head == str(self.conntrack):
                return rest[0] == '-L'
            if head == str(self.core_binary):
                return rest[0] == 'check'
            # runuser only ever carries the SOCKS5 handshake probe (see FakeKernel.run).
            return head in ('ss', 'runuser')
        return [call for call in self.kernel.calls if not read_only(call)]

    def call_index(self, matches):
        """Position of the first simulated command accepted by matches."""
        return next(index for index, call in enumerate(self.kernel.calls) if matches(call))

    def assert_doh_attempt(self, attempt):
        """The DoH path probe as a first ON from a clean OFF runs it, against the simulated Karing."""
        self.assertEqual(set(attempt), {'doh', 'address', 'connect_timeout', 'timeouts', 'timeout', 'greeting',
                                        'connect', 'server_hostname', 'request'})
        self.assertEqual(attempt['address'], ('172.21.32.1', 4066))
        self.assertLessEqual(attempt['connect_timeout'], 4)
        self.assertTrue(all(0 < value <= 8 for value in attempt['timeouts']), attempt['timeouts'])
        self.assertEqual(attempt['greeting'], b'\x05\x01\x00')
        self.assertEqual(attempt['connect'], b'\x05\x01\x00\x01' + socket.inet_aton('1.1.1.1') + b'\x01\xbb')
        self.assertEqual(attempt['server_hostname'], 'cloudflare-dns.com')
        head, _, query = attempt['request'].partition(b'\r\n\r\n')
        self.assertEqual(head, b'POST /dns-query HTTP/1.0\r\nHost: cloudflare-dns.com\r\nAccept: application/dns-message\r\n'
                               b'Content-Type: application/dns-message\r\nContent-Length: 29\r\nConnection: close')
        self.assertEqual(query[2:], struct.pack('!HHHHH', 0x0100, 1, 0, 0, 0) + b'\x07example\x03com\x00\x00\x01\x00\x01')

    def handshake_index(self):
        return self.call_index(lambda call: call[0] == 'runuser')

    def core_check_index(self):
        return self.call_index(lambda call: call[:2] == (str(self.core_binary), 'check'))

    def run_entry(self, action, argv=None):
        """Run the controller's own __main__ block with main() reduced to one action.

        main() needs root and the real lock file. Everything around it is the
        controller's real code, executed here in the patched module namespace: the
        printed message, the recovery hint, the journal record and the exit status.
        With argv, main() is the real one, given those arguments.
        """
        tree = ast.parse(CONTROLLER.read_text(), filename=str(CONTROLLER))
        blocks = [node for node in tree.body
                  if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"]
        self.assertEqual(len(blocks), 1)
        entry = compile(ast.Module(body=blocks[0].body, type_ignores=[]), str(CONTROLLER), 'exec')
        self.g['main'] = self.original['main'] if argv else lambda: self.g[action]()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, 'argv', argv or sys.argv), self.assertRaises(SystemExit) as caught:
            exec(entry, self.g)
        return caught.exception.code, out.getvalue(), err.getvalue()

    def as_root(self, action):
        """The real main() for one action, as sudo runs it (effective UID 0), on the test's paths."""
        self.g['os'] = Euid(0)
        with mock.patch.object(sys, 'argv', ['xq-proxyctl', action]):
            return self.original['main']()

    def assert_on_refused(self, message):
        """ON must fail with this message before changing anything."""
        before, loads, events = self.world(), len(self.kernel.loads), len(self.syslog.records)
        with self.assertRaisesRegex(RuntimeError, re.escape(message)):
            self.capture('on')
        self.assertEqual(self.world(), before)
        self.assertEqual(len(self.kernel.loads), loads)
        self.assertEqual(len(self.syslog.records), events)
        self.assertFalse([call for call in self.kernel.calls
                          if call[:2] in (('systemctl','restart'), ('systemctl','stop'))])

    def assert_clean_on_refused(self, cause, status_issue=None):
        """A clean OFF is exactly as before; the entry point names the cause and gives no OFF hint.
        status_issue: what status OFF names that keeps ON from starting, if it sees it (item 20d)."""
        before = self.world()
        code, out, err = self.run_entry('on')
        self.assertFalse(self.enabled.exists(), 'a refused first ON left the ON marker behind')
        self.assertFalse(self.kernel.guard, 'a refused first ON left the direct-traffic guard installed')
        self.assertFalse(self.runtime.exists(), 'a refused first ON left the runtime marker behind')
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.world(), before)
        self.assertEqual((code, out), (1, ''))
        self.assertEqual(err, 'xq-proxy: ' + cause + UNCHANGED + '\n')
        self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: ' + cause + UNCHANGED)])
        # What was left alone is still a clean OFF.
        result, output = self.capture('status')
        if status_issue is not None:
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常')],
                             ['检查异常：' + status_issue])
            return
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertNotIn('检查异常', output)

    def real_probe(self, resolver, answers, timeout=4):
        self.set_resolver(resolver)
        network = FakeResolverNetwork(answers)
        self.g['socket'] = network
        return self.original['dns_probe'](timeout=timeout), network

    # Resolver snapshot, restore and recovery: unchanged by the DNS redesign.

    def test_regular_snapshot_roundtrip_preserves_bytes_and_mode(self):
        snapshot = self.file_snapshot(b'# original\nsearch example.test\nnameserver 9.9.9.9\n')
        self.assertTrue(self.g['safe_snapshot'](snapshot))
        self.g['restore_resolver'](snapshot)
        self.assertEqual(self.resolv.read_bytes(),base64.b64decode(snapshot['data']))
        self.assertEqual(stat.S_IMODE(self.resolv.stat().st_mode),0o640)

    def test_relative_symlink_roundtrip_preserves_literal(self):
        target = self.resolv.parent/'dns'/'original'
        target.parent.mkdir()
        target.write_text('nameserver 9.9.9.9\n')
        snapshot = {'kind':'symlink','target':'dns/original'}
        self.assertTrue(self.g['safe_snapshot'](snapshot))
        self.g['restore_resolver'](snapshot)
        self.assertEqual(os.readlink(self.resolv),'dns/original')
        self.assertEqual(self.resolv.read_text(),target.read_text())

    def test_self_and_indirect_self_links_rejected(self):
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':'resolv.conf'}))
        alias = self.resolv.parent/'alias'
        alias.symlink_to('resolv.conf')
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':'alias'}))
        parent_alias = self.root/'etc-alias'
        parent_alias.symlink_to(self.resolv.parent)
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':str(parent_alias/'resolv.conf')}))

    def test_loop_dangling_and_managed_symlink_targets_rejected(self):
        first, second = self.resolv.parent/'first', self.resolv.parent/'second'
        first.symlink_to('second'); second.symlink_to('first')
        for target in ('first','does-not-exist'):
            with self.subTest(target=target):
                self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':target}))
        poisoned = self.resolv.parent/'poisoned'
        poisoned.write_bytes(self.managed)
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':'poisoned'}))

    def test_managed_detection_is_exact_for_nameserver(self):
        self.assertTrue(self.g['managed_dns'](b'nameserver 172.30.255.2 # old TUN\n'))
        self.assertTrue(self.g['managed_dns']((self.g['DNS_HEADER']+'\nnameserver 9.9.9.9\n').encode()))
        self.assertFalse(self.g['managed_dns'](b'nameserver 172.30.255.20\n'))
        self.assertFalse(self.g['managed_dns'](b'# nameserver 172.30.255.2\nnameserver 9.9.9.9\n'))
        self.assertFalse(self.g['safe_snapshot'](self.file_snapshot(self.managed)))

    def test_absent_original_restores_absence(self):
        snapshot = {'kind':'absent'}
        self.assertTrue(self.g['safe_snapshot'](snapshot))
        self.g['restore_resolver'](snapshot)
        self.assertFalse(os.path.lexists(self.resolv))

    def test_malformed_snapshot_rejected(self):
        for value in (None,{}, {'kind':'unknown'}, {'kind':'file','data':'%%%','mode':0o644},
                      {'kind':'file','data':'','mode':-1}, {'kind':'symlink','target':''}):
            with self.subTest(value=value):
                self.assertFalse(self.g['safe_snapshot'](value))

    def test_recovery_prefers_saved_baseline(self):
        snapshot = self.file_snapshot()
        self.assertEqual(self.g['recovery_snapshot']({'resolver_before':snapshot}),snapshot)

    def test_recovery_uses_verified_wsl_fallback(self):
        result = self.g['recovery_snapshot']({'resolver_before':self.file_snapshot(self.managed)})
        self.assertEqual(result,self.good)

    def test_invalid_wsl_fallback_raises_without_guessing(self):
        for data in (self.managed,b'nameserver not-an-ip\n',b'# no DNS servers\n'):
            with self.subTest(data=data):
                self.wsl.write_bytes(data)
                with self.assertRaises(RuntimeError):
                    self.g['recovery_snapshot']({'resolver_before':self.file_snapshot(self.managed)})

    # Guard: DNS interception rules.

    def test_guard_intercepts_application_dns_before_conntrack(self):
        text = self.g['guard_text'](self.state)
        rules = chains(text)
        # Output only: what other network namespaces (containers) forward meets no chain of this table.
        self.assertEqual(list(rules), ['dns_zone_output', 'core_mark', 'dns_nat_output', 'output'])
        for form in (text, self.g['guard_text'](self.state, dns_active=False)):
            for hook in ('forward', 'input', 'prerouting', 'postrouting'):
                self.assertNotIn('hook ' + hook, form)
        # The private ranges, one interval set per family.
        self.assertEqual(chains(text, 'set'), {
            'lan_v4': ['type ipv4_addr; flags interval;',
                       'elements = { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 224.0.0.0/4, '
                       '255.255.255.255/32 }'],
            'lan_v6': ['type ipv6_addr; flags interval;', 'elements = { fc00::/7, fe80::/10, ff00::/8 }']})
        zone = rules['dns_zone_output']
        self.assertEqual(zone[0], 'type filter hook output priority raw; policy accept;')
        # First the entry's replies: only the core's sockets may send them, while the kernel's own
        # RST and ICMP error for a missing listener (no socket) still find their mapping. Then the
        # core's sockets leave; every other IPv4 DNS packet, socketless or not, is classified;
        # direct use of the local entry only from a socket.
        self.assertEqual(zone[1:], [
            'ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 meta skuid != 999 counter drop',
            'ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone set 20262',
            'ip saddr 127.0.0.1 icmp type destination-unreachable @th,240,16 40 ct zone set 20262',
            'meta skuid 999 return',
            'meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 ct zone set 20262',
            'meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 ct zone set 20262'])
        # After conntrack, every connection a socket of the core begins carries the core mark.
        self.assertEqual(rules['core_mark'], [
            'type filter hook output priority mangle; policy accept;',
            'meta skuid 999 ct direction original ct mark set ct mark | 0x4000000'])
        nat = rules['dns_nat_output']
        self.assertEqual(nat[0], 'type nat hook output priority -100; policy accept;')
        dnat = ('meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
                'ct mark set ct mark | 0x2000000 dnat ip to 127.0.0.1:40')
        self.assertEqual(nat[-1], dnat)
        self.assertIn('ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 '
                      'ct mark set ct mark | 0x2000000 return', nat)
        # Replies, the core UID and flows outside the owned zone are never translated.
        for rule in ('ct direction reply return', 'meta skuid 999 return', 'ct zone != 20262 return'):
            self.assertLess(nat.index(rule), nat.index(dnat))
        output = rules['output']
        self.assertEqual(output[0], 'type filter hook output priority -10; policy drop;')
        # Translated replies pass first, even to client port 53; untranslated DNS
        # (core UID, IPv6) is still rejected before loopback is accepted.
        self.assertEqual(output[1:4], [
            'oifname "lo" ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone 20262 '
            'ct mark & 0x2000000 != 0 ct direction reply counter accept',
            'meta l4proto { tcp, udp } th dport 53 oifname != "xq-tun" counter reject with icmpx type admin-prohibited',
            'oifname "lo" counter accept'])
        # IPv4 into the TUN, never IPv6 (the router solicitation of a new TUN). The core's sockets reach
        # Karing and nothing else; source-routed packets never pass as private; every other UID's
        # sockets reach the private ranges and nothing else directly. What follows takes only
        # socketless packets: of a flow the core began, to Karing by the physical interface, and to
        # the private ranges (closing packets and errors of their flows, IPv6 neighbour discovery).
        self.assertEqual(output[4:], [
            'meta nfproto ipv4 oifname "xq-tun" counter accept',
            'meta nfproto ipv6 oifname "xq-tun" counter drop',
            'meta skuid 999 ip daddr 172.21.32.1 tcp dport 4066 counter accept',
            'meta skuid 999 ip daddr 172.21.32.1 meta l4proto udp counter accept',
            'exthdr rt exists counter reject with icmpx type admin-prohibited',
            'ip option lsrr exists counter reject with icmpx type admin-prohibited',
            'ip option ssrr exists counter reject with icmpx type admin-prohibited',
            'meta skuid != 999 ip daddr @lan_v4 counter accept',
            'meta skuid != 999 ip6 daddr @lan_v6 counter accept',
            'meta skuid != 999 counter reject with icmpx type admin-prohibited',
            'meta skuid 999 counter reject with icmpx type admin-prohibited',
            'oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 '
            'tcp dport 4066 counter accept',
            'oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 '
            'meta l4proto udp counter accept',
            'oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 '
            'meta l4proto icmp ct state related counter accept',
            'ip daddr @lan_v4 counter accept',
            'ip6 daddr @lan_v6 counter accept',
            'counter reject with icmpx type admin-prohibited'])
        # The two marks are distinct bits.
        self.assertEqual((self.g['CORE_MARK'], self.g['CORE_MARK'] & self.g['DNS_MARK']), (CORE_MARK, 0))

    def test_stopping_guard_rejects_new_dns_without_translation(self):
        active = chains(self.g['guard_text'](self.state))
        text = self.g['guard_text'](self.state, dns_active=False)
        stopping = chains(text)
        self.assertNotIn('dns_nat_output', stopping)
        self.assertNotIn('dnat', text)
        zone = stopping['dns_zone_output']
        # New DNS is refused before conntrack; existing mappings stay classified for removal.
        self.assertEqual(zone[1:3], [
            'meta skuid != 999 meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
            'counter reject with icmpx type admin-prohibited',
            'meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 '
            'counter reject with icmpx type admin-prohibited'])
        self.assertEqual(zone[3:], active['dns_zone_output'][1:])
        # The core keeps its way to Karing, socketless closing packets included, and every other UID
        # its way to the private ranges.
        for chain in ('core_mark', 'output'):
            self.assertEqual(stopping[chain], active[chain])
        self.assertEqual(chains(text, 'set'), chains(self.g['guard_text'](self.state), 'set'))

    # ON.

    def test_fresh_on_does_not_capture_own_dns(self):
        self.make_off()
        self.set_resolver(self.managed)  # stale resolver written by the earlier controller
        self.g['status'] = lambda: 0
        self.capture('on')
        saved = json.loads(self.statefile.read_text())['resolver_before']
        self.assertEqual(saved,self.good)
        # The legacy resolver is migrated back once; ON never points it at the TUN.
        self.assertEqual(os.readlink(self.resolv),str(self.wsl))

    def test_fresh_on_honors_changed_nonmanaged_dns(self):
        self.make_off()
        changed = b'# edited by user while OFF\nnameserver 9.9.9.9\n'
        self.set_resolver(changed, 0o640)
        before = self.resolver_identity()
        self.g['status'] = lambda: 0
        self.capture('on')
        saved = json.loads(self.statefile.read_text())['resolver_before']
        self.assertEqual(saved,self.file_snapshot(changed))
        # WSL and the user keep ownership: ON leaves the file itself untouched.
        self.assertEqual(self.resolver_identity(),before)

    def test_fresh_on_bad_recovery_does_not_enable_guard_or_marker(self):
        self.make_off()
        self.set_resolver(self.managed)
        self.state['resolver_before'] = self.file_snapshot(self.managed)
        self.save(self.state)
        self.wsl.write_bytes(self.managed)
        with self.assertRaisesRegex(RuntimeError, '原 DNS 备份无效'):
            self.capture('on')
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.runtime.exists())
        self.assertFalse(self.kernel.guard)
        self.assertEqual(self.kernel.loads,[])
        self.assertEqual(self.resolv.read_bytes(),self.managed)

    def test_fresh_on_intercepts_dns_without_writing_resolver(self):
        self.make_off()
        before = self.resolver_identity()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), before)
        self.assertIn('代理状态：已开启（公网经代理；私网直连）', output)
        self.assertIn(DNS_TAKEOVER, output)
        self.assertIn(CHECK_OK, output)
        self.assertIn('默认 DNS 连通性：' + PROBE_OK[1], output)
        calls = self.kernel.calls
        # Dependency and ownership checks precede the first change.
        first_change = calls.index(('nft','-f','-'))
        for check in (('nft','-j','list','ruleset'), (str(self.conntrack),'-L','-f','ipv4','--zone','20262'),
                      SS_ENTRY):
            self.assertLess(calls.index(check), first_change)
        self.assertEqual(len(self.kernel.loads), 1)
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertIn(('systemctl','restart','xq-proxy.service'), calls)
        state = self.load_state()
        self.assertEqual((state['phase'], state['dns_active'], state['dns_zone'], state['dns_mark']),
                         ('active', True, 20262, DNS_MARK))
        self.assertEqual(state['guard_digest'], sha256(self.kernel.table))
        # What the core loaded is the record of its start, which attach confirmed; the state keeps none of it.
        self.assertEqual(self.read_record(), {'invocation': self.kernel.invocation,
                                              'config_digest': sha256(self.config.read_bytes()),
                                              'core_digest': sha256(self.core_binary.read_bytes()), 'loaded': True})
        self.assertEqual(os.stat(self.record).st_mode & 0o777, 0o600)
        self.assertFalse({'running_config_digest', 'running_core_digest'} & set(state))
        # The restart waits for a stop and both hooks, within the controller's own wait for the lock.
        self.assertEqual([timeout for call, timeout in self.kernel.timeouts if call == RESTART], [45])
        config = json.loads(self.config.read_text())
        self.assertIn({'type':'direct','tag':'dns-in','listen':'127.0.0.1','listen_port':40}, config['inbounds'])
        # DNS from the entry and the TUN is the core's to answer; ICMP, which SOCKS5 cannot carry, is refused
        # rather than answered by the core's own stack (an echo to any public address would seem to come back).
        self.assertEqual(config['route']['rules'], [{'inbound':'dns-in','action':'hijack-dns'},
                                                    {'inbound':'tun-in','port':53,'action':'hijack-dns'},
                                                    {'network':['icmp'],'action':'reject'}])
        self.assertEqual(config['dns']['servers'][0]['detour'], 'karing')
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.runtime.exists())
        self.assertEqual(self.syslog.records, [
            (syslog.LOG_INFO, 'attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged'),
            (syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + CONTROLLER_ID)])
        self.assertEqual(self.syslog.idents, {('xq-proxyctl', syslog.LOG_PID, syslog.LOG_DAEMON)})

    def test_repeated_healthy_on_keeps_running_core(self):
        before = self.resolver_identity()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertNotIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)
        self.assertEqual(self.resolver_identity(), before)
        self.assertEqual(self.load_state()['guard_digest'], sha256(self.kernel.table))
        self.assertEqual(self.syslog.records,
                         [(syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + CONTROLLER_ID)])

    def test_on_restarts_core_unless_running_version_is_verified(self):
        digests = {'running_config_digest': sha256(self.config.read_bytes()),
                   'running_core_digest': sha256(self.core_binary.read_bytes())}
        cases = (('controller upgrade: no record of the start, only the old digests',
                  lambda: (self.record.unlink(), self.patch_state(**digests))),
                 ('sing-box binary replaced', lambda: self.core_binary.write_bytes(b'upgraded sing-box\n')),
                 ('core started before the current config', lambda: self.write_record(config_digest='0'*64)),
                 ('record of an earlier start', lambda: self.write_record(invocation=invocation(0))),
                 ('start never confirmed', lambda: self.write_record(loaded=False)))
        for label, change in cases:
            with self.subTest(label):
                self.reset()
                change()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)
                self.assertEqual(self.read_record(), {'invocation': self.kernel.invocation,
                                                      'config_digest': sha256(self.config.read_bytes()),
                                                      'core_digest': sha256(self.core_binary.read_bytes()),
                                                      'loaded': True})
                # What the controllers before the record kept goes with the first save.
                self.assertFalse(set(digests) & set(self.load_state()))

    def test_on_migrates_legacy_tun_resolver_once(self):
        # Upgraded while ON from the controller that rewrote resolv.conf on attach.
        self.set_resolver(self.managed)
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(os.readlink(self.resolv), str(self.wsl))
        migrated = self.resolver_identity()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), migrated)

    def test_on_refuses_foreign_conntrack_mark_or_zone_rules(self):
        self.make_off()
        foreign = {
            'ct mark match': [{'match': {'op': '==', 'left': {'ct': {'key': 'mark'}}, 'right': 1}},
                              {'accept': None}],
            'ct zone set': [{'mangle': {'key': {'ct': {'key': 'zone'}}, 'value': 7}}],
            'meta mark from ct mark': [{'mangle': {'key': {'meta': {'key': 'mark'}},
                                                   'value': {'ct': {'key': 'mark'}}}}],
        }
        tables = [('ip', 'mangle', label) for label in foreign] + [('ip', 'xq_proxy', 'ct zone set')]
        for family, table, label in tables:
            with self.subTest(family=family, table=table, rule=label):
                self.kernel.foreign_rules = [{'rule': {'family': family, 'table': table,
                                                       'chain': 'output', 'expr': foreign[label]}}]
                self.assert_on_refused(CT_CONFLICT)
        # Connection-state matches (Docker, ufw) neither read nor set the owned mark or zone.
        self.kernel.foreign_rules = [{'rule': {'family': 'ip', 'table': 'filter', 'chain': 'INPUT', 'expr': [
            {'match': {'op': 'in', 'left': {'ct': {'key': 'state'}}, 'right': ['established', 'related']}},
            {'accept': None}]}}]
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_on_refuses_unclear_dns_conntrack_zone(self):
        self.make_off()
        with self.subTest('zone cannot be listed'):
            self.kernel.zone_list_error = 'conntrack v1.4.8 (conntrack-tools): Operation not supported'
            self.assert_on_refused('无法检查 DNS conntrack zone：conntrack v1.4.8 (conntrack-tools): Operation not supported')
            self.kernel.zone_list_error = None
        with self.subTest('owned zone holds a flow that is not this feature\'s'):
            # Neither mark, and neither entry in either of its tuples.
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK), FOREIGN_FLOW]
            self.assert_on_refused('DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用')
            # status says so as well, as the ON judges it: the one flow, nothing more.
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：' + FOREIGN_IN_ZONE.format(1), output)
        with self.subTest('zone in use without recorded ownership'):
            for key in ('dns_zone', 'dns_mark'):
                self.state.pop(key)
            self.save(self.state)
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            self.assert_on_refused('DNS conntrack zone 20262 已被占用，拒绝启用')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertIn('检查异常：DNS conntrack zone 20262 已被占用（1 条）：xq_proxyon 会因此拒绝启用；'
                          'xq_proxyoff 不会删除不属于本功能的连接，请核对它们的来源，或等它们过期', output)

    def test_on_adopts_own_marked_dns_flows(self):
        # OFF keeps dns_zone/dns_mark, so flows of the previous ON still in their timeout are ours:
        # mappings, and a flow the core itself began from the entry port (its connection mark alone).
        self.make_off()
        self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK | 0x1), ZONE_ENTRY.format(mark=CORE_MARK)]
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_what_this_feature_left_in_the_zone_is_in_nobodys_way_and_goes(self):
        # Neither mark: from the entry for a closed socket, a late answer of the old entry, and a
        # query sent to the entry itself; then a flow the core began from the entry.
        own = [SOCKETLESS_FROM_ENTRY, LATE_OLD_ANSWER, TO_THE_ENTRY, ZONE_ENTRY.format(mark=CORE_MARK)]
        conntrack = str(self.conntrack)
        def zone_deletes():
            return [index for index, call in enumerate(self.kernel.calls)
                    if call[:2] == (conntrack, '-D') and call[1:] != CONNTRACK_DELETE]
        with self.subTest('a clean ON deletes it before its first change'):
            self.make_off()
            self.kernel.zone_entries = list(own)
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            deletes = zone_deletes()
            self.assertTrue(deletes)
            self.assertLess(max(deletes), self.kernel.calls.index(('nft','-f','-')))
            # Each flow without a mark by exactly its original tuple; every flow of the core mark by that mark.
            self.assertEqual([self.kernel.calls[index][1:] for index in deletes], [
                ('-D', '-f', 'ipv4', '--zone', '20262', '-p', 'tcp', '-s', '127.0.0.1', '-d', '10.255.255.254',
                 '--sport', '40', '--dport', '41000'),
                ('-D', '-f', 'ipv4', '--zone', '20262', '-p', 'udp', '-s', '127.0.0.1', '-d', '10.255.255.254',
                 '--sport', '1053', '--dport', '42000'),
                ('-D', '-f', 'ipv4', '--zone', '20262', '-p', 'udp', '-s', '127.0.0.1', '-d', '127.0.0.1',
                 '--sport', '43000', '--dport', '40'),
                CORE_MARK_DELETE])
            self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('OFF deletes it once its guard is gone, and the next ON starts'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] + own
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            deletes = zone_deletes()
            self.assertTrue(deletes)
            self.assertGreater(min(deletes), self.kernel.calls.index(('nft','delete','table','inet','xq_proxy')))
            self.assertEqual(self.kernel.zone_entries, [])
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
        with self.subTest('a delete that does not take: OFF says so, and the OFF it suggests completes'):
            self.reset()
            self.kernel.zone_entries = list(own)
            self.kernel.zone_delete_error = (1, 'conntrack v1.4.8 (conntrack-tools): Operation failed: Device or resource busy')
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertEqual(str(caught.exception),
                             '清理 DNS conntrack zone 20262 中本功能留下的连接失败：删除 3 轮后仍有 4 条（它们不再影响网络，'
                             '会自行过期）：conntrack v1.4.8 (conntrack-tools): Operation failed: Device or resource busy')
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'disabling')
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
            self.kernel.zone_delete_error = None
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('someone else\'s: ON refuses over it, status says so, neither deletes it'):
            self.make_off()
            self.kernel.zone_entries = [SOCKETLESS_FROM_ENTRY, FOREIGN_FLOW]
            self.kernel.calls.clear()
            before = self.world()
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), 'DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用；未改变网络')
            self.assertEqual((self.world(), self.mutations()), (before, []))
            self.assertEqual(self.kernel.zone_entries, [SOCKETLESS_FROM_ENTRY, FOREIGN_FLOW])
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                             ['检查异常：' + FOREIGN_IN_ZONE.format(1)])
            self.assertIn('建议执行：先处理上面列出的问题（xq_proxyoff 不会删除不属于本功能的连接或网络接口），再执行 xq_proxyon', output)
            # OFF takes what is its own and leaves the rest: it has completed, and says what is in the way.
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
            self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
            # Once that has expired, ON starts.
            self.kernel.zone_entries.clear()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)

    def leftover_in_block_only_window(self):
        """The last ACK of a TCP query whose socket closed while the block-only guard was loaded, sent
        through the TUN: in the zone by the time the full guard replaces that guard, after the checks."""
        def sent(args, data):
            if (args == ('nft','-f','-') and 'dns_nat_output' in chains(data or '') and self.kernel.loads
                    and 'dns_nat_output' not in chains(self.kernel.loads[-1])):
                self.kernel.on_call = None
                self.kernel.zone_entries.append(BLOCK_ONLY_LEFTOVER)
        self.kernel.on_call = sent

    def test_what_the_block_only_guard_leaves_in_the_zone_is_this_features_own(self):
        own = self.g['own_flow']
        with self.subTest('a TCP or UDP flow whose original tuple goes to port 53, whatever its mark'):
            udp = ('udp      17 25 src=172.30.255.1 dst=203.0.113.53 sport=41000 dport=53 [UNREPLIED] '
                   'src=203.0.113.53 dst=172.30.255.1 sport=53 dport=41000 mark=0 zone=20262 use=1')
            for line in (BLOCK_ONLY_LEFTOVER, udp, udp.replace(' mark=0 ', ' mark=1 ')):
                self.assertTrue(own(line), line)
            # Port 53 elsewhere than as the destination of its original tuple, or another protocol: not by this.
            answer = ('udp      17 25 src=203.0.113.53 dst=172.30.255.1 sport=53 dport=41000 [UNREPLIED] '
                      'src=172.30.255.1 dst=203.0.113.53 sport=41000 dport=53 mark=0 zone=20262 use=1')
            sctp = ('sctp     132 3 CLOSED src=172.30.255.1 dst=203.0.113.53 sport=41000 dport=53 [UNREPLIED] '
                    'src=203.0.113.53 dst=172.30.255.1 sport=53 dport=41000 mark=0 zone=20262 use=1')
            for line in (answer, sctp, FOREIGN_FLOW):
                self.assertFalse(own(line), line)
        conntrack = str(self.conntrack)
        # Exactly its original tuple, in the zone.
        delete = (conntrack, '-D', '-f', 'ipv4', '--zone', '20262', '-p', 'tcp', '-s', '172.30.255.1',
                  '-d', '203.0.113.53', '--sport', '58726', '--dport', '53')
        listing = (conntrack, *ZONE_LIST)
        with self.subTest('a clean ON deletes it by its original tuple before its first change, and lists again'):
            self.make_off()
            self.kernel.zone_entries = [BLOCK_ONLY_LEFTOVER]
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            calls = self.kernel.calls
            self.assertEqual([call for call in calls if call[:2] == (conntrack, '-D')], [delete])
            self.assertLess(calls.index(listing, calls.index(delete)), calls.index(('nft','-f','-')))
            self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('OFF deletes it once its guard is gone, and is off without residue'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK), BLOCK_ONLY_LEFTOVER]
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            self.assertNotIn('检查异常', output)
            self.assertNotIn(ZONE_AFTER_OFF, output)
            calls = self.kernel.calls
            self.assertGreater(calls.index(delete), calls.index(('nft','delete','table','inet','xq_proxy')))
            self.assertLess(calls.index(delete), calls.index(listing, calls.index(delete)))
            self.assertEqual(self.kernel.zone_entries, [])
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_INFO, 'off completed: owned DNS mappings, routes and guard removed' + OFF_DONE + '; ' + CONTROLLER_ID))
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
        # Where the block-only guard is loaded while ON: a repair over a lost guard, and an entry move.
        for label, prepare in (('a repair ON', lambda: self.lose_guard('table deleted')),
                               ('an entry move', self.older_controllers_on)):
            with self.subTest(label + ' whose block-only stage leaves one completes, healthy'):
                self.reset()
                prepare()
                self.leftover_in_block_only_window()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn('代理状态：已开启（公网经代理；私网直连）', output)
                self.assertNotIn('检查异常', output)
                self.assertEqual(self.syslog.records[-1],
                                 (syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + CONTROLLER_ID))
                # In nobody's way: kept by a repeated ON, deleted by the next OFF, like the rest of its kind.
                self.assertIn(BLOCK_ONLY_LEFTOVER, self.kernel.zone_entries)
                self.assertEqual(self.capture('status')[0], 0)
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.kernel.zone_entries, [])

    def test_someone_elses_flow_in_the_zone_keeps_on_from_starting_but_fails_no_off(self):
        # Neither mark, neither entry, not to port 53: status names it and ON refuses over it. It changes
        # no network and is nothing this feature left: xq_proxyoff and the boot unit complete (exit 0),
        # and say what is in the way of the next ON.
        refused = 'DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用；未改变网络'
        with self.subTest('status while ON'):
            self.kernel.zone_entries = [FOREIGN_FLOW]
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：' + FOREIGN_IN_ZONE.format(1), output)
        with self.subTest('xq_proxyoff'):
            code, out, err = self.run_entry('off')
            self.assertEqual((code, err), (0, ''))
            lines = out.splitlines()
            self.assertEqual(lines[0], '代理状态：OFF，但开启会被拒绝')
            self.assertEqual([line for line in lines if line.startswith('检查异常：')],
                             ['检查异常：' + FOREIGN_IN_ZONE.format(1)])
            self.assertEqual(lines[-1], ZONE_AFTER_OFF)
            self.assertEqual(self.syslog.records[-1], (syslog.LOG_WARNING, 'off completed: ' + ZONE_KEEPS_ON + CONTROLLER_ID))
            self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'off')
        with self.subTest('once OFF: status still fails, ON still refuses, a repeated OFF completes'):
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertNotIn(ZONE_AFTER_OFF, output)
            self.kernel.calls.clear()
            before = self.world()
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), refused)
            self.assertEqual((self.world(), self.mutations()), (before, []))
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
        with self.subTest('boot-off at a start of the distribution'):
            self.reset()
            self.kernel.zone_entries = [FOREIGN_FLOW]
            code, out, err = self.boot_off_as_systemd()
            self.assertEqual((code, err), (0, ''))
            self.assertIn('代理状态：OFF，但开启会被拒绝', out)
            self.assertEqual(out.splitlines()[-1], ZONE_AFTER_OFF)
            self.assertFalse(self.enabled.exists())
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_WARNING, 'boot-off completed: ' + ZONE_KEEPS_ON + CONTROLLER_ID))
            self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
        with self.subTest('a zone in use that the record does not own'):
            # A record without the zone and mark (lost, or of a controller before them): none of it is known to be ours.
            self.reset()
            for key in ('dns_zone', 'dns_mark'):
                del self.state[key]
            self.save(self.state)
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertIn('检查异常：DNS conntrack zone 20262 已被占用（1 条）', output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
        with self.subTest('what is left of this feature still fails OFF, beside it or not'):
            self.reset()
            self.kernel.zone_entries = [FOREIGN_FLOW]
            # The mappings cannot be listed once more at the end: nothing shows that none is left.
            self.kernel.mapping_list_errors = [None, 'conntrack v1.4.8 (conntrack-tools): Operation not permitted']
            result, output = self.capture('off')
            self.assertEqual(result, 1, output)
            # Revision D (item 20a): what cannot be listed is not called residue found.
            self.assertIn('代理状态：OFF，但无法核实是否还有残留', output)
            self.assertIn('检查异常：无法列出本功能 DNS conntrack 映射：conntrack v1.4.8 (conntrack-tools): '
                          'Operation not permitted', output)
            self.assertNotIn(ZONE_AFTER_OFF, output)
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_WARNING, 'off completed: could not verify that nothing is left' + OFF_DONE + '; '
                              + CONTROLLER_ID))

    def test_on_refuses_foreign_dns_port_listener(self):
        with self.subTest('another process while the core holds 127.0.0.1:40'):
            self.kernel.listen('udp   UNCONN 0      0      0.0.0.0:40 0.0.0.0:* ino:52011 sk:3005 <->', (777, 'dnsmasq'))
            # A repeated ON refuses before re-applying the guard.
            self.assert_on_refused('DNS 端口 40 已被其他进程占用，拒绝启用：udp 0.0.0.0:40 由 dnsmasq（pid 777）'
                                   '以 uid 0 监听')
        with self.subTest('any listener while the service has no main process'):
            self.make_off()
            self.kernel.foreign_listeners.clear()
            self.kernel.holders.clear()
            self.kernel.listen('tcp   LISTEN 0      4096   127.0.0.1:40 0.0.0.0:* uid:1000 ino:52012 sk:3006 <->',
                               (4242, 'python3'))
            self.assert_on_refused('DNS 端口 40 已被其他进程占用，拒绝启用：tcp 127.0.0.1:40 由 python3（pid 4242）'
                                   '以 uid 1000 监听')

    def entry_intruders(self):
        """Sockets on the entry port that are not the core's: how each comes about, and how it is named."""
        def core_shares():
            # The core's own UDP socket, held by a second process as well.
            self.kernel.listening['-u'] = False
            self.kernel.listen('udp   UNCONN 0      0      127.0.0.1:40 0.0.0.0:* uid:999 ino:3668 sk:1002 '
                               'cgroup:/system.slice/xq-proxy.service <->', (4242, 'sing-box'), (4300, 'helper'))
        def imitating_cgroup():
            # Before the core has bound UDP. ss prints a cgroup path as its owner named it, spaces
            # and all, after the socket's own words: here one in a delegated subtree of the user's
            # that reads like the core's process, uid and inode. Nothing holds the socket here
            # (its descriptor only travels in a message).
            self.kernel.listening['-u'] = False
            self.kernel.listen('udp   UNCONN 0      0      127.0.0.1:40 0.0.0.0:* uid:1000 ino:5555 sk:7 '
                               'cgroup:/user.slice/user-1000.slice/user@1000.service/app.slice/x pid=4242,fd=9) '
                               'uid:999 ino:3668 <->')
        def added(line, *holders):
            return lambda: self.kernel.listen(line, *holders)
        return (
            ('another process on the entry', added(FOREIGN_LISTENER, FOREIGN_HOLDER),
             ['udp 127.0.0.1:40 由 dnsmasq（pid 777）以 uid 0 监听']),
            ('IPv6 dual-stack wildcard', added('tcp   LISTEN 0      4096   *:40 *:* uid:1000 ino:52013 sk:3007 '
                                               'cgroup:/user.slice v6only:0 <->', (31337, 'evil')),
             ['tcp *:40 由 evil（pid 31337）以 uid 1000 监听']),
            # Another distribution in this network namespace: no process here holds it, whatever its UID.
            ('a process ss cannot name', added('udp   UNCONN 0      0      0.0.0.0:40 0.0.0.0:* uid:999 '
                                               'ino:52014 sk:3008 <->'),
             ['udp 0.0.0.0:40 由看不到的进程以 uid 999 监听']),
            ('the core shares a socket', core_shares,
             ['udp 127.0.0.1:40 由 sing-box（pid 4242）、helper（pid 4300）以 uid 999 监听']),
            # A process name may imitate the main process; it is only ever a name.
            ('a name that imitates the main process', added(
                'tcp   LISTEN 0      4096   127.0.0.2:40 0.0.0.0:* uid:1000 ino:52015 sk:3009 cgroup:/user.slice <->',
                (777, 'pid=4242,fd=9)')),
             ['tcp 127.0.0.2:40 由 pid=4242,fd=9)（pid 777）以 uid 1000 监听']),
            ('a cgroup path that imitates the core', imitating_cgroup,
             ['udp 127.0.0.1:40 由看不到的进程以 uid 1000 监听']),
            # The same, read from its end, would say uid 999 of a socket that is uid 1000's.
            ('a cgroup path that names another uid', added(
                'udp   UNCONN 0      0      127.0.0.2:40 0.0.0.0:* uid:1000 ino:5556 sk:8 '
                'cgroup:/user.slice/user-1000.slice/user@1000.service/app.slice/y uid:999 ino:1 <->',
                (31337, 'evil')),
             ['udp 127.0.0.2:40 由 evil（pid 31337）以 uid 1000 监听']),
            # The main process with sockets of another UID than the core's on record (e.g. the unit
            # was edited to run as root): not the core's either, and then the entry is incomplete.
            ('the main process as another UID', lambda: setattr(self.kernel, 'listener_uid', 0),
             ['udp 127.0.0.1:40 由 sing-box（pid 4242）以 uid 0 监听',
              'tcp 127.0.0.1:40 由 sing-box（pid 4242）以 uid 0 监听']),
        )

    def test_the_entry_is_the_cores_only_by_its_main_pid_and_uid(self):
        incomplete = '检查异常：本地 DNS TCP/UDP 40 监听不完整'
        for label, intrude, named in self.entry_intruders():
            with self.subTest(label):
                self.reset()
                intrude()
                said = ENTRY_TAKEN + '；'.join(named)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + said, output)
                self.assertEqual(incomplete in output, label in ('the core shares a socket',
                                                                 'a cgroup path that imitates the core',
                                                                 'the main process as another UID'))
                self.assertIn(NOT_PROBED, output)
                # ss is never asked for the processes: their names, like a cgroup path, are their owners' words.
                self.assertNotIn(SS_WITH_PROCESSES, self.kernel.calls)
                # A repeated ON refuses before it changes anything, and names them.
                self.assert_on_refused('DNS 端口 40 已被其他进程占用，拒绝启用：' + '；'.join(named))
                # attach gives a started core no route while they are there.
                self.kernel.tun_created()
                self.kernel.calls.clear()
                with self.assertRaises(RuntimeError) as caught:
                    self.attach()
                self.assertEqual(str(caught.exception), said + '；guard 保留，拒绝附加路由')
                self.assertEqual(self.mutations(), [])
                self.assertNotIn(TUN_ROUTE, self.kernel.routes4)
        with self.subTest('the core alone, by both transports on exactly the entry'):
            self.reset()
            self.assertEqual(self.g['dns_entry'](self.load_state()), (True, []))
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
        with self.subTest('ss cannot list the entry'):
            self.reset()
            original = self.kernel.run
            def failing(args, **kwargs):
                if list(args) == given(SS_ENTRY):
                    self.kernel.calls.append(SS_ENTRY)
                    raise RuntimeError(' '.join(args) + ': Cannot open netlink socket: Protocol not supported')
                return original(args, **kwargs)
            self.g['run'] = failing
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：无法核对本地 DNS 入口 127.0.0.1:40 的监听：' + ' '.join(given(SS_ENTRY))
                          + ': Cannot open netlink socket: Protocol not supported', output)

    def test_attach_refuses_an_intruder_that_binds_while_it_waits(self):
        self.started()
        self.kernel.listening['-u'] = False     # the core has not bound UDP yet
        def meanwhile(seconds):
            self.sleeps.append(seconds)
            self.kernel.foreign_listeners[:] = [FOREIGN_LISTENER]
            self.kernel.holders[52011] = [FOREIGN_HOLDER]
        self.g['time'] = SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=meanwhile)
        before = self.statefile.read_bytes()
        with self.assertRaises(RuntimeError) as caught:
            self.attach()
        self.assertEqual(str(caught.exception),
                         ENTRY_TAKEN + 'udp 127.0.0.1:40 由 dnsmasq（pid 777）以 uid 0 监听；guard 保留')
        self.assertEqual(self.sleeps, [0.1])
        # Not confirmed: systemd stops this core, and its TUN route goes with its TUN.
        self.assertEqual(self.statefile.read_bytes(), before)
        self.assertIs(self.read_record()['loaded'], False)
        self.assertEqual(self.syslog.records, [])

    def test_on_without_conntrack_refuses_before_any_change(self):
        for label, remove in (('missing', lambda: self.conntrack.unlink()),
                              ('not executable', lambda: self.conntrack.chmod(0o644))):
            with self.subTest(label):
                self.reset()
                self.make_off()
                remove()
                self.assert_on_refused(NEED_CONNTRACK)
                # Only the read-only classification of the OFF state preceded the refusal.
                self.assertEqual(self.kernel.calls, RESIDUE_PROBES)

    def test_on_without_local_dns_listener_fails_closed(self):
        self.make_off()
        before = self.resolver_identity()
        self.kernel.listening['-u'] = False
        # ON only sees systemd's generic job failure; attach's 40 message is covered by
        # test_attach_waits_briefly_for_both_local_dns_listeners.
        job_failed = '/usr/bin/systemctl restart xq-proxy.service: Job for xq-proxy.service failed'
        with self.assertRaisesRegex(RuntimeError, re.escape(job_failed)) as caught:
            self.capture('on')
        # Past the proof of a clean ON the network has changed, and the message does not say otherwise.
        self.assertNotIn('未改变网络', str(caught.exception))
        # DNS stays translated to the dead local entry: no fallback to the WSL resolver.
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertTrue(self.enabled.exists())
        self.assertEqual(self.resolver_identity(), before)

    def test_on_with_failing_default_dns_keeps_guard(self):
        self.probe_result = (False, '10.255.255.254: timed out')
        result, output = self.capture('on')
        self.assertEqual(result, 1, output)
        self.assertTrue(self.kernel.guard)
        self.assertTrue(self.enabled.exists())
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_WARNING, 'on completed: health check failed; direct-traffic guard retained; '
                                              + CONTROLLER_ID))

    # Clean OFF → ON: Karing and the configuration are proven before the first change.

    def test_clean_on_with_unreachable_karing_changes_nothing(self):
        cases = (('port closed', {'karing_connect_error': ConnectionRefusedError(111, 'Connection refused')}, REFUSED),
                 ('no answer to connect', {'karing_connect_error': TimeoutError('timed out')}, 'TimeoutError: timed out'),
                 ('silent after connect', {'karing_reply': TimeoutError('timed out')}, 'TimeoutError: timed out'),
                 ('not a SOCKS5 server', {'karing_reply': b'HT'}, 'unexpected SOCKS5 reply 4854'),
                 ('no acceptable method', {'karing_reply': b'\x05\xff'}, 'unexpected SOCKS5 reply 05ff'),
                 ('closed without reply', {'karing_reply': b''}, 'unexpected SOCKS5 reply (connection closed)'))
        for prepare in (self.make_off, self.fresh_install):
            for label, upstream, reason in cases:
                with self.subTest(prepare=prepare.__name__, upstream=label):
                    self.reset()
                    prepare()
                    vars(self.kernel).update(upstream)
                    self.assert_clean_on_refused(KARING_FAILED + reason)
                    (attempt,) = self.kernel.handshakes
                    self.assertEqual((attempt['address'], attempt['connect_timeout']), (('172.21.32.1', 4066), 4))
                    # Karing refused first: no configuration was generated or checked.
                    self.assertEqual(self.kernel.checked, [])

    def test_clean_on_with_rejected_core_config_changes_nothing(self):
        # As sing-box 1.14.4 prints it: colored even on a pipe, naming the file it was given.
        detail = 'decode config at {}: outbounds[0].server_port: json: cannot unmarshal number 70000'
        def no_config_directory():
            self.fresh_install()
            self.config.parent.rmdir()
            # The candidate then goes to the default temporary directory; keep that inside the sandbox.
            scratch = self.root/'tmp'
            scratch.mkdir(exist_ok=True)
            self.addCleanup(setattr, tempfile, 'tempdir', tempfile.tempdir)
            tempfile.tempdir = str(scratch)
        for prepare in (self.make_off, self.fresh_install, no_config_directory):
            with self.subTest(prepare=prepare.__name__):
                self.reset()
                prepare()
                candidates = self.config.parent if self.config.parent.is_dir() else self.root/'tmp'
                self.kernel.core_check_error = '\x1b[31mFATAL\x1b[0m[0000] ' + detail + '\n'
                self.assert_clean_on_refused('代理核心配置未通过 sing-box check：FATAL[0000] '
                                             + detail.format('<待安装的 sing-box.json>'))
                # Karing answered first. Then the core judged, as a candidate that never replaced
                # the installed file, exactly the configuration this ON would have installed.
                self.assertEqual(len(self.kernel.handshakes), 1)
                self.assertLess(self.handshake_index(), self.core_check_index())
                ((path, text),) = self.kernel.checked
                self.assertEqual(Path(path).parent, candidates)
                self.assertNotEqual(Path(path), self.config)
                self.assertFalse(os.path.lexists(path))
                self.assertEqual(json.loads(text), self.g['config']({'host':'172.21.32.1','interface':'eth0'}))

    def test_clean_on_with_unusable_resolver_changes_nothing(self):
        no_ipv4 = '默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）'
        def dangling():
            self.resolv.unlink()
            self.resolv.symlink_to(self.root/'wsl'/'missing.conf')
        cases = (('IPv6 only', lambda: self.set_resolver(b'nameserver fd00::53\n'), no_ipv4),
                 # glibc asks the first three alone: the IPv4 server after them, never.
                 ('IPv4 only as the fourth', lambda: self.set_resolver(
                     b'nameserver fd00::1\nnameserver fd00::2\nnameserver fd00::3\nnameserver 9.9.9.9\n'), FOURTH_ONLY),
                 # glibc's default would be taken over, but a link to nothing cannot be put back by OFF.
                 ('dangling WSL link', dangling, '当前 DNS 无法安全备份，拒绝开启代理'))
        for label, change, cause in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                change()
                self.assert_clean_on_refused(cause)
                # Refused on local evidence: Karing was not contacted and nothing was generated.
                self.assertEqual(self.kernel.handshakes, [])
                self.assertEqual(self.kernel.checked, [])

    def test_clean_on_conflicts_change_nothing_and_say_so(self):
        def no_account(name):
            raise KeyError(f"getpwnam(): name not found: '{name}'")
        foreign_zone = {'rule': {'family': 'ip', 'table': 'mangle', 'chain': 'output',
                                 'expr': [{'mangle': {'key': {'ct': {'key': 'zone'}}, 'value': 7}}]}}
        cases = (
            ('routing table in use', lambda: self.kernel.routes4.append({'dst':'default','dev':'eth9'}),
             'Reserved routing table is already in use'),
            ('TUN subnet routed elsewhere', lambda: self.kernel.main_routes.append({'dst':'172.30.0.0/16','dev':'eth1'}),
             'TUN subnet overlaps an existing route'),
            ('no physical default gateway', lambda: self.kernel.main_routes.pop(0), 'No physical IPv4 default gateway'),
            ('service account missing', lambda: self.g.update(pwd=SimpleNamespace(getpwnam=no_account)),
             '专用账号 xq-proxy 不存在'),
            ('probe cannot run as the service account',
             lambda: setattr(self.kernel, 'runuser_error', (1, 'runuser: cannot set groups: Operation not permitted\n')),
             '无法以 xq-proxy 身份执行 Karing 握手检查：runuser: cannot set groups: Operation not permitted'),
            ('foreign DNS listener', lambda: self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER), PORT_TAKEN),
            ('foreign conntrack zone rule', lambda: self.kernel.foreign_rules.append(foreign_zone), CT_CONFLICT),
            # This message has always ended with the statement; it is not appended twice.
            ('conntrack missing', lambda: self.conntrack.unlink(), NEED_CONNTRACK[:-len(UNCHANGED)]),
        )
        for label, conflict, cause in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                conflict()
                self.assert_clean_on_refused(cause)
                self.assertEqual(self.kernel.checked, [])

    def test_clean_on_proves_karing_and_config_before_first_change(self):
        for prepare in (self.make_off, self.fresh_install):
            with self.subTest(prepare=prepare.__name__):
                self.reset()
                prepare()
                untouched, seen = self.switch_state(), {}
                self.kernel.on_handshake = lambda: seen.setdefault('handshake', self.switch_state())
                self.kernel.on_core_check = lambda: seen.setdefault('core check', self.switch_state())
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                # No marker, state, guard, route or configuration had been written when Karing
                # and the core were consulted.
                self.assertEqual(seen, {'handshake': untouched, 'core check': untouched})
                calls = self.kernel.calls
                first_change = calls.index(self.mutations()[0])
                self.assertEqual(calls[first_change], ('nft','-f','-'))
                # Read-only conflict checks, then Karing, then the core, then the first guard load.
                for check in (('nft','-j','list','ruleset'), (str(self.conntrack),'-L','-f','ipv4','--zone','20262'),
                              SS_ENTRY,
                              ('ip','-j','-4','route','show','table','main')):
                    self.assertLess(calls.index(check), self.handshake_index())
                self.assertLess(self.handshake_index(), self.core_check_index())
                self.assertLess(self.core_check_index(), calls.index(('nft','--check','-f','-')))
                self.assertLess(calls.index(('nft','--check','-f','-')), first_change)
                # One probe of the core's whole DNS path as the service account, with bounded waits:
                # the greeting, a CONNECT to the DoH server, TLS by its name, one DoH query.
                (attempt,) = self.kernel.handshakes
                self.assert_doh_attempt(attempt)
                # One check: the candidate the core approved is what was installed afterwards.
                ((path, text),) = self.kernel.checked
                self.assertNotEqual(Path(path), self.config)
                self.assertFalse(os.path.lexists(path))
                self.assertEqual(text, self.config.read_text())
                self.assertTrue(self.enabled.exists())
                self.assertTrue(self.runtime.exists())
                self.assertIn('dns_nat_output', chains(self.kernel.table))
                self.assertEqual(self.load_state()['phase'], 'active')

    # ON with an ON marker or with residue: guard first, as before; a failure removes nothing.

    def test_repeated_on_with_unreachable_karing_keeps_guard(self):
        self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
        installed = self.kernel.table
        code, out, err = self.run_entry('on')
        self.assertEqual((code, out), (1, ''))
        # Both guard loads of a repeated ON (the saved guard first, then the one for the
        # re-detected endpoint) precede the handshake, and the guard stays.
        loads = [index for index, call in enumerate(self.kernel.calls) if call == ('nft','-f','-')]
        self.assertEqual(len(loads), 2)
        self.assertLess(loads[-1], self.handshake_index())
        self.assertTrue(self.kernel.guard)
        self.assertEqual(self.kernel.table, installed)
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.runtime.exists())
        # The working core and its routes were not touched: the guard loads were the only changes.
        self.assertTrue(self.kernel.core)
        self.assertEqual(self.g['route_issues'](self.load_state()), [])
        self.assertEqual(self.mutations(), [('nft','-f','-')] * 2)
        # The cause is named without a traceback; the recovery hint is still given.
        self.assertEqual(err, 'xq-proxy: ' + KARING_FAILED + REFUSED + '\n' + OFF_HINT + '\n')
        self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: ' + KARING_FAILED + REFUSED)])
        # Once Karing answers again, the same command completes with the same core process.
        self.kernel.karing_connect_error = None
        self.kernel.calls.clear()
        code, out, err = self.run_entry('on')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('代理状态：已开启（公网经代理；私网直连）', out)
        self.assertNotIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)

    def test_on_over_residue_stays_guard_first(self):
        def guard_left():       # e.g. an OFF that failed after stopping the core
            self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state, dns_active=False)
            self.patch_state(phase='disabling')
        def core_left():
            self.kernel.core = self.kernel.link_up = True
        cases = (('guard table', guard_left), ('running core', core_left),
                 ('legacy TUN resolver', lambda: self.set_resolver(self.managed)))
        for label, residue in cases:
            for karing_up in (False, True):
                with self.subTest(residue=label, karing_up=karing_up):
                    self.reset()
                    self.make_off()
                    residue()
                    # status and ON share one definition of residue.
                    result, output = self.capture('status')
                    self.assertEqual(result, 1)
                    self.assertIn('检查异常：OFF 状态仍有代理核心、防火墙或 TUN DNS 残留', output)
                    core, resolver = self.kernel.core, self.resolver_identity()
                    seen = []
                    self.kernel.on_handshake = lambda: seen.append(
                        (self.enabled.exists(), self.kernel.guard, 'dns_nat_output' in chains(self.kernel.table)))
                    if karing_up:
                        result, output = self.capture('on')
                        self.assertEqual(result, 0, output)
                    else:
                        self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
                        with self.assertRaises(RuntimeError) as caught:
                            self.capture('on')
                        self.assertNotIn('未改变网络', str(caught.exception))
                        # Whatever was left keeps running or stays as it was.
                        self.assertEqual(self.kernel.core, core)
                        self.assertEqual(self.resolver_identity(), resolver)
                        self.assertFalse([call for call in self.kernel.calls if call[:2] in (
                            ('systemctl','restart'), ('systemctl','stop'), ('nft','delete'))])
                    # Marker and guard were in place before Karing was consulted, and remain.
                    self.assertEqual(seen, [(True, True, True)])
                    self.assertTrue(self.enabled.exists())
                    self.assertTrue(self.runtime.exists())
                    self.assertIn('dns_nat_output', chains(self.kernel.table))

    def test_on_over_route_residue_is_refused_without_touching_protection(self):
        # Rule 18402 as this version adds it, and as the controllers before 2026-11-28 did.
        for family, left in (('rules4', RULES4[11]), ('rules6', LEGACY_RULE)):
            for guarded in (False, True):
                with self.subTest(family=family, guarded=guarded):
                    self.reset()
                    self.make_off()
                    self.add_rules('-' + family[-1], left)
                    if guarded:     # an OFF that failed before removing routes and guard
                        self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state, dns_active=False)
                        self.patch_state(phase='disabling')
                    result, output = self.capture('status')
                    self.assertEqual(result, 1)
                    self.assertIn(f'检查异常：OFF 状态仍有 1 条 -{family[-1]} 策略路由残留', output)
                    self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
                    self.kernel.calls.clear()
                    self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
                    before = self.world()
                    code, _, err = self.run_entry('on')
                    # This feature's own rule without an ON marker: an OFF that has not completed,
                    # named as such, and the way on is that OFF. Nothing is adopted or changed.
                    self.assertEqual(code, 1)
                    self.assertEqual(err, 'xq-proxy: 上一次 xq_proxyoff 没有完成：本功能的策略路由'
                                          f'（-{family[-1]} 1 条）还在；请先执行 xq_proxyoff，再执行 xq_proxyon\n'
                                          + INCOMPLETE_OFF + '\n')
                    self.assertEqual(self.world(), before)
                    self.assertEqual(self.mutations(), [])
                    self.assertEqual(self.kernel.handshakes, [])
        for label, rules4, routes4, said in (
                # Someone else's objects at the reserved priority or in the table: the conflict
                # refusal as it always was, word for word, with this feature's own beside them too.
                ('a rule of someone else at a reserved priority', [{'priority': 18402, 'src': 'all', 'table': '254'}], [],
                 'Reserved policy routing priority is already in use (-4: 18402; reserved: 18388–18395, 18400–18402)'),
                ('ours and someone else\'s', [LEGACY_RULE, {'priority': 18401, 'src': 'all', 'table': '254'}], [],
                 'Reserved policy routing priority is already in use (-4: 18401; reserved: 18388–18395, 18400–18402)'),
                ('a route of someone else in the table', [LEGACY_RULE],
                 [BLACKHOLE_ROUTE, {'dst': '192.0.2.0/24', 'dev': 'eth0', 'scope': 'link', 'flags': []}],
                 'Reserved routing table is already in use'),
                # This feature's own route alone is an OFF that has not completed as well.
                ('the resident blackhole alone', [], [BLACKHOLE_ROUTE],
                 '上一次 xq_proxyoff 没有完成：本功能的路由表 20260 中的路由（-4 1 条）还在；'
                 '请先执行 xq_proxyoff，再执行 xq_proxyon')):
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.add_rules('-4', *rules4)
                self.kernel.routes4.extend(copy.deepcopy(routes4))
                self.kernel.calls.clear()
                before = self.world()
                foreign_only = label == 'a rule of someone else at a reserved priority'
                code, _, err = self.run_entry('on')
                self.assertEqual(code, 1)
                # Only someone else's: the clean-OFF path, which says that nothing was changed.
                self.assertEqual(err, 'xq-proxy: ' + said + ('；未改变网络' if foreign_only else '') + '\n'
                                      + ('' if foreign_only else INCOMPLETE_OFF + '\n'))
                self.assertEqual(self.world(), before)
                self.assertEqual(self.mutations(), [])

    def interrupt_at(self, command, when=None):
        """Stop the controller where it would run this command (and when, given what it would be
        fed, says so), as a SIGKILL would: nothing after it runs."""
        def stop(args, data):
            if args == command and (when is None or when(data)):
                self.kernel.on_call = None
                raise Interrupted(' '.join(args))
        self.kernel.on_call = stop

    def test_on_after_an_off_that_did_not_complete_names_it_and_off_completes_it(self):
        # An OFF killed after the core has stopped and the mappings are gone, where the first rule
        # would go: the ON marker is gone already, the block-only guard is loaded, and every rule
        # and route of this feature is left (the TUN route went with the TUN).
        self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
        self.interrupt_at(('ip','-4','rule','del','pref','18388','iif','lo','ipproto','udp','dport','53','lookup','20260'))
        with self.assertRaises(Interrupted):
            self.capture('off')
        self.assertFalse(self.enabled.exists())
        self.assertEqual(self.load_state()['phase'], 'disabling')
        self.assertTrue(self.kernel.guard)
        self.assertFalse(self.kernel.core)
        self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))
        # The record of the stopped core's start went with it.
        self.assertFalse(self.record.exists())
        left = ('上一次 xq_proxyoff 没有完成：本功能的策略路由（-4 11 条、-6 6 条）和路由表 20260 中的路由'
                '（-4 1 条、-6 1 条）还在；请先执行 xq_proxyoff，再执行 xq_proxyon')
        with self.subTest('ON refuses, names what is left, and changes nothing'):
            self.kernel.calls.clear()
            before = self.world()
            code, out, err = self.run_entry('on')
            self.assertEqual(code, 1)
            self.assertEqual(err, 'xq-proxy: ' + left + '\n' + INCOMPLETE_OFF + '\n')
            self.assertEqual(self.world(), before)
            self.assertEqual(self.mutations(), [])
            self.assertEqual(self.syslog.records[-1], (syslog.LOG_ERR, 'controller failed: ' + left))
        with self.subTest('status names the residue and OFF as the way'):
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertIn('检查异常：OFF 状态仍有 11 条 -4 策略路由残留', output)
            self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
        with self.subTest('the OFF that is suggested completes, and ON then starts'):
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertFalse(self.kernel.guard)
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertTrue(self.enabled.exists())

    def test_a_clean_on_stopped_once_its_guard_is_loaded_leaves_a_record_off_cleans_up_by(self):
        for label, prepare in (('after a completed OFF', self.make_off), ('on a fresh install', self.fresh_install)):
            with self.subTest(label):
                self.reset()
                prepare()
                # Killed once the full guard is loaded, before the controller has read it back.
                self.interrupt_at(('nft','--stateless','list','table','inet','xq_proxy'),
                                  when=lambda _: ('nft','-f','-') in self.kernel.calls)
                with self.assertRaises(Interrupted):
                    self.capture('on')
                self.assertIn('dns_nat_output', chains(self.kernel.table))
                state = self.load_state()
                recorded = tuple(state.get(key) for key in ('phase', 'dns_zone', 'dns_mark', 'dns_port'))
                # The loaded guard maps the queries of the moment.
                self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 2
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + NOT_COMPLETE, output)
                # OFF removes them, as the mappings of this feature they are; the next ON starts.
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertIn((str(self.conntrack), *CONNTRACK_DELETE), self.kernel.calls)
                self.assertEqual(self.kernel.zone_entries, [])
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                # Because the record saved before that load named this feature's zone, mark and entry.
                self.assertEqual(recorded, ('starting', 20262, DNS_MARK, 40))

    def test_a_clean_on_stopped_before_its_first_guard_records_its_own_entry(self):
        self.make_off()
        # Killed with the ON marker written, where the first guard would be checked.
        self.interrupt_at(('nft','--check','-f','-'), when=lambda _: self.enabled.exists())
        with self.assertRaises(Interrupted):
            self.capture('on')
        self.assertFalse(self.kernel.guard)
        state = self.load_state()
        recorded = tuple(state.get(key) for key in ('dns_zone', 'dns_mark', 'dns_port'))
        # Nothing of an entry move: no mapping of this record leads anywhere but 127.0.0.1:40.
        result, output = self.capture('status')
        self.assertEqual(result, 1)
        self.assertIn('检查异常：防直连规则表缺失', output)
        self.assertNotIn('1053', output)
        # A repair ON that a listener on the entry refuses: the block-only guard, and still no move.
        self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER)
        with self.assertRaises(RuntimeError) as caught:
            self.capture('on')
        self.assertEqual(str(caught.exception), PENDING + PORT_TAKEN + '。' + BLOCKING + BLOCKING_WAYS)
        result, output = self.capture('status')
        self.assertNotIn(MOVE_PENDING, output)
        self.assertNotIn('1053', output)
        self.assertEqual(self.load_state().get('dns_port'), 40)
        # Once the listener has gone, ON completes.
        self.kernel.foreign_listeners.clear()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.load_state()['dns_port'], 40)
        # Because the first record named this feature's zone, mark and its own entry.
        self.assertEqual(recorded, (20262, DNS_MARK, 40))

    def test_a_repeated_on_stopped_before_the_guard_of_a_new_endpoint_keeps_the_old_record(self):
        moved = {'dst': 'default', 'gateway': '172.22.48.1', 'dev': 'eth0'}
        def recreated_account():
            # The service account recreated with another UID: the core systemd starts next has it.
            self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=998))
            def restarted_as_998():
                self.kernel.listener_uid = 998
                self.original['attach']()
            self.kernel.on_restart = restarted_as_998
        for label, change, new in (
                ('the Windows gateway moved', lambda: self.kernel.main_routes.__setitem__(0, moved), '172.22.48.1'),
                ('the core account has another UID', recreated_account, 'meta skuid 998 ')):
            with self.subTest(label):
                self.reset()
                change()
                old = (self.state['host'], self.state['interface'], self.state['uid'])
                guard = self.kernel.table
                # Killed where the guard for the new endpoint would be checked.
                self.interrupt_at(('nft','--check','-f','-'), when=lambda data: new in data)
                with self.assertRaises(Interrupted):
                    self.capture('on')
                result, output = self.capture('status')
                # Not a guard of another controller version: no upgrade has happened. A gateway
                # that is not the one on record is named; the running core of the old UID, the
                # guard and the record still agree with one another.
                self.assertNotIn(STALE_GUARD, output)
                moved_gateway = label == 'the Windows gateway moved'
                self.assertEqual(result, 1 if moved_gateway else 0, output)
                self.assertEqual('检查异常：代理上游与当前 Windows 网关或网卡不一致' in output, moved_gateway)
                # The guard of the old endpoint is loaded (re-applied first), and the record says so.
                state = self.load_state()
                self.assertEqual((state['host'], state['interface'], state['uid']), old)
                self.assertEqual(self.kernel.table, guard)
                self.assertEqual(self.g['guard_condition'](state), 'full')
                # The next ON completes on the new endpoint.
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn(new, self.kernel.table)

    # attach (ExecStartPost of xq-proxy.service).

    def test_attach_routes_tun_without_touching_resolver(self):
        # An ON whose core systemd starts: attach gives it its routes and confirms the start, but only
        # on() completes the ON (it saves the phase).
        self.patch_state(phase='starting')
        self.kernel.forget_routes()
        self.started()
        self.assertEqual(self.read_record(), {'invocation': self.kernel.invocation,
                                              'config_digest': sha256(self.config.read_bytes()),
                                              'core_digest': sha256(self.core_binary.read_bytes()), 'loaded': False})
        before, recorded = self.resolver_identity(), self.statefile.read_bytes()
        self.attach()
        self.assertEqual(self.resolver_identity(), before)
        self.assertEqual(self.g['route_issues'](self.load_state()), [])
        self.assertEqual(self.statefile.read_bytes(), recorded)
        self.assertIs(self.read_record()['loaded'], True)
        self.assertEqual(os.stat(self.record).st_mode & 0o777, 0o600)
        self.assertEqual(self.syslog.records, [
            (syslog.LOG_INFO, 'attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged')])

    def test_attach_waits_briefly_for_both_local_dns_listeners(self):
        for label, change in (('UDP missing', lambda: self.kernel.listening.update({'-u': False})),
                              ('TCP missing', lambda: self.kernel.listening.update({'-t': False})),
                              ('not loopback', lambda: setattr(self.kernel, 'dns_bind', '0.0.0.0:40'))):
            with self.subTest(label):
                self.kernel.listening, self.kernel.dns_bind = {'-t': True, '-u': True}, '127.0.0.1:40'
                self.started()
                change()
                self.sleeps.clear()
                with self.assertRaisesRegex(RuntimeError, re.escape('本地 DNS TCP/UDP 40 未监听；guard 保留')):
                    self.attach()
                self.assertEqual(self.sleeps, [0.1] * 30)
                self.assertTrue(self.kernel.guard)
                self.assertIs(self.read_record()['loaded'], False)
        self.assertEqual(self.syslog.records, [])

    def test_attach_refuses_to_route_without_guard_table(self):
        # A core restarted by systemd after "nft flush ruleset" must not re-attach unguarded routes.
        self.kernel.guard, self.kernel.table = False, ''
        self.kernel.forget_routes()
        self.started()
        self.kernel.calls.clear()
        with self.assertRaisesRegex(RuntimeError, re.escape('防直连规则表 inet xq_proxy 不存在（可能被 nft flush ruleset 清空）；'
                                                            '拒绝附加路由。请执行 xq_proxyon 重建')):
            self.attach()
        self.assertEqual(self.mutations(), [])
        self.assertEqual((self.kernel.rules4, self.kernel.routes4), ([LOCAL_RULE, MAIN_RULE, DEFAULT_RULE], []))
        self.assertIs(self.read_record()['loaded'], False)
        self.assertEqual(self.syslog.records, [])

    # The record of the core's start: prepare (ExecStartPre=+) writes it, attach confirms it, on() requires it.

    def test_prepare_records_what_the_start_loads(self):
        self.record.unlink()
        new = self.kernel.new_start()
        self.kernel.calls.clear()
        with mock.patch.dict(os.environ, {'INVOCATION_ID': new}):
            self.original['prepare']()
        # Files only: nothing is run, nothing of the kernel's is asked.
        self.assertEqual(self.kernel.calls, [])
        self.assertEqual(self.record.read_text(), json.dumps(
            {'invocation': new, 'config_digest': sha256(self.config.read_bytes()),
             'core_digest': sha256(self.core_binary.read_bytes()), 'loaded': False}, indent=2) + '\n')
        self.assertEqual((stat.S_IMODE(os.stat(self.record).st_mode), stat.S_IMODE(os.stat(self.lock_dir).st_mode)),
                         (0o600, 0o700))
        self.assertEqual(sorted(os.listdir(self.lock_dir)), ['core.json'])
        # Only for a start of the unit, and only while ON: a refusal fails the start, and writes nothing.
        for label, environment, change, said in (
                ('no $INVOCATION_ID', {}, lambda: None,
                 '没有 systemd 的 $INVOCATION_ID：prepare 只由 xq-proxy.service 的 ExecStartPre 执行；拒绝启动核心'),
                ('not one of systemd\'s', {'INVOCATION_ID': 'not-an-invocation'}, lambda: None,
                 '没有 systemd 的 $INVOCATION_ID：prepare 只由 xq-proxy.service 的 ExecStartPre 执行；拒绝启动核心'),
                ('OFF', {'INVOCATION_ID': new}, self.enabled.unlink, '代理开关为 OFF（没有 ON 标记）；拒绝启动核心'),
                ('no core binary', {'INVOCATION_ID': new}, self.core_binary.unlink, '代理核心配置或二进制不可检查（')):
            with self.subTest(label):
                self.reset()
                self.record.unlink()
                change()
                with mock.patch.dict(os.environ, environment), self.assertRaises(RuntimeError) as caught:
                    self.original['prepare']()
                self.assertTrue(str(caught.exception).startswith(said), str(caught.exception))
                self.assertFalse(self.record.exists())
        with self.subTest('systemd does not start the core prepare refuses'):
            self.reset()
            self.kernel.calls.clear()
            pid = self.kernel.main_pid
            self.kernel.on_prepare = lambda: (_ for _ in ()).throw(RuntimeError('prepare refused'))
            self.kernel.core = False
            result = self.kernel.run(given(RESTART), check=False)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(self.kernel.core)
            self.assertEqual(self.kernel.main_pid, pid)

    def test_attach_routes_only_the_start_prepare_recorded(self):
        refused = NOT_RECORDED
        unreadable = f'核心启动记录 {self.record} 无法读取'
        not_alone = f'核心启动记录 {self.record} 不是 root 专用的普通文件（应为 root 所有、权限 0600）；guard 保留，拒绝附加路由'
        def fifo():
            self.record.unlink()
            os.mkfifo(self.record, 0o600)
        def linked():
            elsewhere = self.root/'elsewhere.json'
            elsewhere.write_bytes(self.record.read_bytes())
            self.record.unlink()
            self.record.symlink_to(elsewhere)
        cases = (
            # systemd started the core without prepare (a unit of the version before), or a start
            # prepare did not record: the record is of an earlier start, which attach may have confirmed.
            ('a start without prepare', lambda: self.kernel.new_start(), refused),
            ('no record at all', lambda: self.record.unlink(), refused),
            ('the start already confirmed', lambda: self.write_record(loaded=True), refused),
            ('the configuration changed since prepare', lambda: self.config.write_text('{}\n'), refused),
            ('the binary changed since prepare', lambda: self.core_binary.write_bytes(b'upgraded sing-box\n'), refused),
            ('without $INVOCATION_ID', lambda: os.environ.pop('INVOCATION_ID'), refused),
            ('not JSON', lambda: self.record.write_text('{"invocation": \n'), unreadable + '（不是 JSON 对象）；guard 保留，拒绝附加路由'),
            ('not an object', lambda: self.record.write_text('[]\n'), unreadable + '（不是 JSON 对象）；guard 保留，拒绝附加路由'),
            ('readable by others', lambda: self.record.chmod(0o644), not_alone),
            ('another owner', lambda: self.g.update(LOCK_OWNER=os.getuid() + 1), None),
            ('a FIFO', fifo, not_alone),
            ('a link', linked, unreadable + '（Too many levels of symbolic links）；guard 保留，拒绝附加路由'))
        for label, change, said in cases:
            with self.subTest(label):
                self.reset()
                self.started()
                # attach has the $INVOCATION_ID of the start systemd runs, once that has changed.
                in_environment = label == 'without $INVOCATION_ID'
                if not in_environment:
                    change()
                with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.invocation}):
                    if in_environment:
                        change()
                    record = self.record.read_bytes() if self.record.is_file() and not self.record.is_symlink() else None
                    self.kernel.calls.clear()
                    with self.assertRaises(RuntimeError) as caught:
                        self.original['attach']()
                if said is None:
                    # The lock directory is checked first, as the lock's: not the owner's, nothing in it is read.
                    self.assertTrue(str(caught.exception).startswith(f'控制锁目录 {self.lock_dir} 不是 root 专用的目录'))
                else:
                    self.assertEqual(str(caught.exception), said)
                self.assertEqual(self.mutations(), [])
                self.assertNotIn(TUN_ROUTE, self.kernel.routes4)
                if record is not None:
                    self.assertEqual(self.record.read_bytes(), record)
                self.assertEqual(self.syslog.records, [])

    def test_on_completes_only_for_the_start_attach_confirmed(self):
        def skipped():
            # The unit's condition is not met (the unit names another ON marker): systemctl restart
            # stops the core and exits 0 without a start, and the InvocationID stays the last start's.
            self.kernel.condition = self.root/'another-marker'
        def no_attach():
            self.kernel.on_restart = None       # a start whose attach never ran
        for label, change, fault in (('a start the unit\'s condition skipped', skipped, NO_RECORD),
                                     ('a start attach did not confirm', no_attach, UNCONFIRMED)):
            for how in ('first ON', 'repeated ON, core stopped'):
                with self.subTest(label, how=how):
                    self.reset()
                    if how == 'first ON':
                        self.make_off()
                    else:
                        # The record of the start that ran is confirmed: only one of the new start may pass.
                        self.kernel.core = False
                        self.kernel.tun_gone()
                    change()
                    with self.assertRaises(RuntimeError) as caught:
                        self.capture('on')
                    self.assertEqual(str(caught.exception),
                                     f'systemctl restart xq-proxy.service 已返回，但{fault}；guard 保留')
                    self.assertEqual(self.load_state()['phase'], 'starting')
                    self.assertTrue(self.kernel.guard)
                    self.assertTrue(self.enabled.exists())
                    result, output = self.capture('status')
                    self.assertEqual(result, 1, output)
                    self.assertIn('检查异常：' + NOT_COMPLETE, output)
        with self.subTest('the restart has a wait of its own, within the wait for the lock'):
            unit = CONTROLLER.with_name('xq-proxy.service').read_text()
            seconds = {key: int(value) for key, value in re.findall(r'^(Timeout(?:Start|Stop)Sec)=(\d+)$', unit, re.M)}
            # A stop, then prepare and attach, each within TimeoutStartSec.
            self.assertGreaterEqual(self.g['RESTART_TIMEOUT'], seconds['TimeoutStopSec'] + 2 * seconds['TimeoutStartSec'])
            self.assertLess(self.g['RESTART_TIMEOUT'], self.g['LOCK_WAIT'])

    def test_on_does_not_complete_over_an_unreadable_record(self):
        # After the restart, a record that is not root's own JSON object, or an InvocationID systemd does
        # not show, confirms no start either: the ON stays incomplete, with the guard kept.
        def not_root_only():
            self.original['attach']()
            self.record.chmod(0o644)
        def not_an_object():
            self.original['attach']()
            self.record.write_text('[]\n')
            self.record.chmod(0o600)
        def no_invocation():
            self.original['attach']()
            self.kernel.invocation_error = (1, 'Failed to connect to bus: No such file or directory')
        for label, confirmed, fault in (
                ('readable by others', not_root_only,
                 f'核心启动记录 {self.record} 不是 root 专用的普通文件（应为 root 所有、权限 0600）'),
                ('not a JSON object', not_an_object, f'核心启动记录 {self.record} 无法读取（不是 JSON 对象）'),
                ('the InvocationID cannot be read', no_invocation,
                 '无法读取 xq-proxy.service 的 InvocationID：Failed to connect to bus: No such file or directory')):
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.kernel.on_restart = confirmed
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('on')
                self.assertEqual(str(caught.exception), f'systemctl restart xq-proxy.service 已返回，但{fault}；guard 保留')
                self.assertEqual(self.load_state()['phase'], 'starting')
                self.assertTrue(self.kernel.guard)
                self.assertTrue(self.enabled.exists())
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('检查异常：' + NOT_COMPLETE, output)

    def test_the_core_unit_runs_prepare_and_attach_as_root(self):
        unit = CONTROLLER.with_name('xq-proxy.service').read_text().splitlines()
        installed = runpy.run_path(str(CONTROLLER), run_name='unit_check')
        lines = [line for line in unit if line.startswith(('ExecStartPre=', 'ExecStart=', 'ExecStartPost=',
                                                           'ConditionPathExists=', 'StandardInput='))]
        # Revision D (item 17): the configuration prepare checked, on standard input, read once.
        self.assertEqual(lines, ['ConditionPathExists=' + str(installed['ENABLED']),
                                 f'ExecStartPre=+{installed["INSTALLED"]} prepare',
                                 'StandardInput=file:' + str(installed['CONF']),
                                 'ExecStart=/usr/bin/sing-box run -c stdin',
                                 f'ExecStartPost=+{installed["INSTALLED"]} attach'])
        self.assertEqual(installed['INSTALLED'], '/usr/local/sbin/xq-proxyctl')

    def test_the_state_keeps_nothing_of_the_running_core(self):
        # A state file of the controllers before the record: their digests go with the next save, also
        # where the core is kept.
        self.patch_state(running_config_digest=sha256(self.config.read_bytes()),
                         running_core_digest=sha256(self.core_binary.read_bytes()))
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.kernel.main_pid, pid)
        self.assertFalse({'running_config_digest', 'running_core_digest'} & set(self.load_state()))

    # Guard lost while ON: the block-only guard goes back before anything that may refuse.

    def lose_guard(self, how):
        """While ON, the recorded guard is deleted (nft flush ruleset) or emptied (nft flush chain)."""
        if how == 'table deleted':
            self.kernel.guard, self.kernel.table = False, ''
        else:
            text = self.kernel.table
            start = text.index('      chain output {')
            end = text.index('      }', start)
            self.kernel.table = (text[:start] + '      chain output {\n'
                                 '        type filter hook output priority -10; policy drop;\n' + text[end:])

    def record_blocking_guard(self, phase='repairing'):
        """What a refused repair leaves: the block-only guard loaded and on record, phase repairing.

        With phase active: the shutdown-stage guard of an OFF that stopped with its guard kept,
        on record under an ON marker that a later ON wrote before it was interrupted."""
        text = self.g['guard_text'](self.state, dns_active=False)
        self.kernel.table = text
        self.patch_state(guard_digest=sha256(text), guard_source=sha256(text + sha256(text)),
                         dns_active=False, phase=phase)

    def refusal_causes(self):
        """Read-only checks ON runs before it changes a running installation: the label, how to
        cause the refusal, the cause as a blocking refusal names it, and the check's command."""
        return (('foreign conntrack mark rule', lambda: self.kernel.foreign_rules.append(FOREIGN_MARK_RULE),
                 CT_CONFLICT, ('nft','-j','list','ruleset')),
                # Its own words end in "network unchanged", which a blocking refusal can no longer say.
                ('conntrack missing', lambda: self.conntrack.unlink(), NEED_CONNTRACK[:-len(UNCHANGED)], None),
                ('foreign DNS listener', lambda: self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER),
                 PORT_TAKEN, SS_ENTRY))

    def test_repair_on_loads_blocking_guard_before_any_check_that_refuses(self):
        for loss, condition in (('table deleted', 'missing'), ('rules altered', 'altered')):
            for label, cause, said, check in self.refusal_causes():
                for core in ('running', 'stopped'):
                    with self.subTest(guard=loss, refused_for=label, core=core):
                        self.reset()
                        if core == 'stopped':       # crashed, or systemd gave up after the start limit
                            self.kernel.core = False
                            self.kernel.tun_gone()
                        self.lose_guard(loss)
                        cause()
                        pid, routes = self.kernel.main_pid, copy.deepcopy(self.kernel.routes4)
                        code, out, err = self.run_entry('on')
                        message = PENDING + said + '。' + BLOCKING + BLOCKING_WAYS
                        # Refused, and it says what holds now; the guard it names is really loaded.
                        self.assertEqual((code, out), (1, ''))
                        self.assertEqual(err, 'xq-proxy: ' + message + '\n' + OFF_HINT + '\n')
                        self.assertNotIn('未改变网络', err)
                        # The first change, and the only one, is the block-only guard: no NAT, new DNS rejected.
                        self.assertEqual(self.mutations(), [('nft','-f','-')])
                        self.assertEqual(self.kernel.loads, [self.g['guard_text'](self.state, dns_active=False)])
                        self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                        if check:
                            self.assertLess(self.kernel.calls.index(('nft','-f','-')), self.kernel.calls.index(check))
                        state = self.load_state()
                        self.assertEqual((state['phase'], state['dns_active'], state['guard_digest']),
                                         ('repairing', False, sha256(self.kernel.table)))
                        self.assertEqual(state['guard_source'], sha256(self.kernel.table + state['guard_digest']))
                        self.assertTrue(self.enabled.exists())
                        # Nothing else was touched: no core start or stop, no route change.
                        self.assertEqual((self.kernel.main_pid, self.kernel.routes4), (pid, routes))
                        self.assertEqual(self.syslog.records, [
                            (syslog.LOG_WARNING, f'guard {condition} while ON: block-only guard loaded before the checks'),
                            (syslog.LOG_ERR, 'controller failed: ' + message)])
                        result, output = self.capture('status')
                        self.assertEqual(result, 1)
                        self.assertIn('代理状态：ON，但配置异常', output)
                        self.assertIn('检查异常：' + PENDING + BLOCKING + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭',
                                      output)
                        self.assertIn('DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）', output)
                        self.assertNotIn('DNS 接管或防直连规则与已安装摘要不匹配', output)

    def test_refused_on_over_the_guard_on_record_changes_nothing(self):
        for label, cause, said, _ in self.refusal_causes():
            with self.subTest('full guard on record', refused_for=label):
                self.reset()
                cause()
                self.assert_on_refused(said)
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('on')
                # The check's own words, as before: nothing was changed, nothing is claimed.
                self.assertEqual(str(caught.exception), NEED_CONNTRACK if label == 'conntrack missing' else said)
                self.assertNotIn(PENDING, str(caught.exception))
            with self.subTest('block-only guard on record', refused_for=label):
                self.reset()
                self.record_blocking_guard()
                cause()
                before, loads, events = self.world(), len(self.kernel.loads), len(self.syslog.records)
                for _ in range(2):      # asked again it is refused again, and still nothing changes
                    with self.assertRaises(RuntimeError) as caught:
                        self.capture('on')
                    self.assertEqual(str(caught.exception), PENDING + said + '。' + BLOCKING + BLOCKING_WAYS)
                    self.assertEqual(self.world(), before)
                    self.assertEqual(len(self.kernel.loads), loads)
                self.assertEqual(len(self.syslog.records), events)
                self.assertEqual(self.mutations(), [])

    def test_on_after_a_refused_repair_completes_it(self):
        for core in ('running', 'stopped'):
            with self.subTest(core=core):
                self.reset()
                if core == 'stopped':
                    self.kernel.core = False
                    self.kernel.tun_gone()
                self.lose_guard('table deleted')
                self.kernel.foreign_rules.append(FOREIGN_MARK_RULE)
                with self.assertRaises(RuntimeError):
                    self.capture('on')
                self.kernel.foreign_rules.clear()       # the reason is gone
                self.kernel.calls.clear()
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn('代理状态：已开启（公网经代理；私网直连）', output)
                self.assertNotIn('检查异常', output)
                state = self.load_state()
                self.assertEqual((state['phase'], state['dns_active']), ('active', True))
                self.assertIn('dns_nat_output', chains(self.kernel.table))
                restarts = [call for call in self.kernel.calls if call == RESTART]
                if core == 'running':
                    # The kept core gets nothing new but its guard: same process, no restart.
                    self.assertEqual((restarts, self.kernel.main_pid), ([], pid))
                else:
                    self.assertEqual(len(restarts), 1)
                    self.assertLess(self.kernel.calls.index(RESET_FAILED), self.kernel.calls.index(RESTART))

    def test_off_is_the_other_way_out_of_a_refused_repair(self):
        self.lose_guard('table deleted')
        self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER)
        with self.assertRaises(RuntimeError):
            self.capture('on')
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertFalse(self.kernel.guard)
        self.assertEqual(self.load_state()['phase'], 'off')

    def test_entry_hint_names_the_guard_as_it_is_loaded(self):
        with self.subTest('ON marker, guard lost, the block-only guard cannot be loaded either'):
            self.lose_guard('table deleted')
            self.kernel.load_error = 'Error: Could not process rule: Operation not supported'
            before = self.statefile.read_bytes()
            code, out, err = self.run_entry('on')
            self.assertEqual((code, out), (1, ''))
            self.assertEqual(err, 'xq-proxy: /usr/sbin/nft -f -: Error: Could not process rule: Operation not supported\n'
                             + GUARD_LOST_HINT + '\n')
            self.assertNotIn(OFF_HINT, err)
            self.assertEqual(self.statefile.read_bytes(), before)
        with self.subTest('ExecStartPost after nft flush ruleset'):
            self.reset()
            self.lose_guard('table deleted')
            self.kernel.tun_created()
            code, out, err = self.run_entry('attach')
            self.assertEqual(code, 1)
            self.assertTrue(err.endswith(GUARD_LOST_HINT + '\n'), err)
        with self.subTest('a failure where the state directory cannot be read: no hint, and no traceback'):
            # (An ordinary account never gets this far: see the test of its one message.)
            self.reset()
            def denied():
                raise PermissionError(13, 'Permission denied', '/var/lib/xq-proxy/enabled')
            def failing():
                raise RuntimeError('Usage: xq-proxyctl on|off|status')
            self.g.update(ENABLED=SimpleNamespace(exists=denied), failing=failing)
            code, out, err = self.run_entry('failing')
            self.assertEqual((code, out, err), (1, '', 'xq-proxy: Usage: xq-proxyctl on|off|status\n'))
            self.g['ENABLED'] = self.enabled

    def test_status_calls_takeover_paused_only_while_the_block_only_guard_is_loaded(self):
        paused = 'DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）'
        self.record_blocking_guard()
        result, output = self.capture('status')
        self.assertEqual(result, 1)
        self.assertIn(paused, output)
        for label, change, said in (
                ('edited after it was recorded', lambda: setattr(self.kernel, 'table', self.kernel.table + '# edited\n'),
                 '检查异常：DNS 接管或防直连规则与已安装摘要不匹配'),
                ('deleted', lambda: (setattr(self.kernel, 'guard', False), setattr(self.kernel, 'table', '')),
                 '检查异常：防直连规则表缺失')):
            with self.subTest(label):
                self.reset()
                self.record_blocking_guard()
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                # What is loaded is no longer known to be the block-only guard, so nothing says it is.
                self.assertNotIn(paused, output)
                self.assertNotIn(BLOCKING, output)
                self.assertIn(said, output)
                self.assertIn('检查异常：' + PENDING + '防直连规则曾丢失，这次修复没有完成。'
                              '请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭', output)

    # attach: only the recorded full guard, only an exactly addressed TUN that is up.

    def test_attach_gives_routes_only_to_the_full_guard_on_record(self):
        cases = (('rules altered', lambda: self.lose_guard('rules altered'),
                  '已加载的防直连规则与记录不一致；拒绝附加路由。请执行 xq_proxyon 重新加载'),
                 ('block-only guard on record', self.record_blocking_guard,
                  PENDING + '防直连规则停在只阻断形态；拒绝附加路由。请执行 xq_proxyon 继续'))
        for label, change, said in cases:
            with self.subTest(label):
                self.reset()
                change()
                self.started()                  # systemd restarted the core: a new TUN without a route
                self.kernel.calls.clear()
                before = self.statefile.read_bytes()
                with self.assertRaises(RuntimeError) as caught:
                    self.attach()
                self.assertEqual(str(caught.exception), said)
                self.assertEqual(self.mutations(), [])
                self.assertNotIn(TUN_ROUTE, self.kernel.routes4)
                self.assertEqual(self.statefile.read_bytes(), before)
                self.assertEqual(self.syslog.records, [])
        with self.subTest('rules an earlier controller version loaded are still routed'):
            self.reset()
            self.state.pop('guard_source')
            self.save(self.state)
            self.started()
            self.attach()
            self.assertIn(TUN_ROUTE, self.kernel.routes4)

    def test_attach_waits_for_the_exact_address_and_up(self):
        self.started()
        # The core creates the TUN, gives it its address, and only then sets it up.
        self.kernel.tun_script = [None, ([], False), ([('172.30.255.1', 30)], False), TUN_READY]
        switch = self.sysctl/'ipv6'/'conf'/'xq-tun'/'disable_ipv6'
        seen = []
        self.kernel.on_tun_query = lambda: seen.append(switch.read_text().strip() if switch.exists() else None)
        self.kernel.calls.clear()
        self.sleeps.clear()
        self.attach()
        calls = self.kernel.calls
        queries = [index for index, call in enumerate(calls) if call == TUN_QUERY]
        self.assertEqual(len(queries), 4)
        self.assertEqual(self.sleeps, [0.1] * 3)
        # The route is asked for once, after the TUN was seen up with its address.
        self.assertEqual([call for call in calls if call == TUN_ROUTE_REPLACE], [TUN_ROUTE_REPLACE])
        self.assertLess(queries[-1], calls.index(TUN_ROUTE_REPLACE))
        # IPv6 went off as soon as the device existed, before it was up.
        self.assertEqual(seen, ['0', '0', '1', '1'])
        self.assertEqual(self.g['route_issues'](self.load_state()), [])

    def test_attach_gives_up_naming_what_is_missing(self):
        prefix = '等待约 5 秒后，'
        suffix = '；guard 保留，拒绝附加路由'
        cases = (('never appears', None, '仍查不到 TUN xq-tun（ip 退出码 1：Device "xq-tun" does not exist.）'),
                 ('no IPv4 address', ([], False), 'TUN xq-tun 的 IPv4 地址仍不是唯一的 172.30.255.1/30（现有：无）'),
                 ('another address', ([('172.30.255.5', 30)], True),
                  'TUN xq-tun 的 IPv4 地址仍不是唯一的 172.30.255.1/30（现有：172.30.255.5/30）'),
                 ('a second address', ([('172.30.255.1', 30), ('10.9.9.9', 8)], True),
                  'TUN xq-tun 的 IPv4 地址仍不是唯一的 172.30.255.1/30（现有：172.30.255.1/30、10.9.9.9/8）'),
                 ('never set up', ([('172.30.255.1', 30)], False),
                  'TUN xq-tun 已有地址 172.30.255.1/30，但仍未启用（UP），内核不接受经它的路由'))
        for label, state, missing in cases:
            with self.subTest(label):
                self.reset()
                self.started()
                self.kernel.tun_script = [state] * 50
                self.kernel.calls.clear()
                self.sleeps.clear()
                before = self.statefile.read_bytes()
                with self.assertRaises(RuntimeError) as caught:
                    self.attach()
                self.assertEqual(str(caught.exception), prefix + missing + suffix)
                self.assertEqual(self.sleeps, [0.1] * 50)
                self.assertEqual(self.mutations(), [])
                self.assertTrue(self.kernel.guard)
                self.assertEqual(self.statefile.read_bytes(), before)

    def test_attach_checks_the_switch_again_before_touching_routes(self):
        self.started()
        self.kernel.tun_script = [([('172.30.255.1', 30)], False), TUN_READY]
        # OFF begins while attach waits: it removes the marker before it stops the core.
        self.kernel.on_tun_query = lambda: self.enabled.unlink(missing_ok=True)
        self.kernel.calls.clear()
        with self.assertRaises(RuntimeError) as caught:
            self.attach()
        self.assertEqual(str(caught.exception), '关闭操作已开始，拒绝附加路由')
        self.assertEqual(self.mutations(), [])
        self.assertNotIn(TUN_ROUTE, self.kernel.routes4)

    def test_attach_turns_ipv6_off_on_its_own_tun_only(self):
        self.started()
        switch = self.sysctl/'ipv6'/'conf'/'xq-tun'/'disable_ipv6'
        self.assertEqual(switch.read_text(), '0\n')
        others = {path: path.read_text() for path in self.sysctl.rglob('*') if path.is_file() and path != switch}
        self.attach()
        self.assertEqual(switch.read_text(), '1\n')
        # Nothing else: not all, not default, not eth0, no rp_filter anywhere.
        self.assertEqual({path: path.read_text() for path in self.sysctl.rglob('*')
                          if path.is_file() and path != switch}, others)

    def windows_outside_lan(self):
        """An ON whose Windows host, Karing's, is outside the private ranges: 198.18.0.1, as in
        tests/netns-check.py. Moved there by an ON, as a changed Windows gateway is."""
        self.kernel.main_routes = [{'dst': 'default', 'gateway': '198.18.0.1', 'dev': 'eth0'},
                                   {'dst': '198.18.0.0/15', 'dev': 'eth0'}]
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.load_state()['host'], '198.18.0.1')
        self.kernel.calls.clear()
        self.syslog.records.clear()

    def test_status_reports_tun_ipv6_and_strict_reverse_path_filtering(self):
        def write(name, value):
            (self.sysctl/name).write_text(value + '\n')
        strict = '检查异常：eth0 的反向路径过滤为严格模式（rp_filter=1），会丢弃 Karing 的回包'
        # The kernel applies the larger of all and the interface. Strict filtering drops Karing's
        # replies only where Karing's host is outside the private ranges: rule 18402 sends the check
        # of a reply's source into the TUN, while for a host inside them its private range's rule
        # sends it to main, where the reply came in.
        cases = (('IPv6 back on the TUN', {'ipv6/conf/xq-tun/disable_ipv6': '0'},
                  '检查异常：自有 TUN 的 IPv6 未关闭（内核会向它发送被 guard 丢弃的 IPv6 控制包）'),
                 ('all strict', {'ipv4/conf/all/rp_filter': '1'}, strict),
                 ('eth0 strict', {'ipv4/conf/all/rp_filter': '0', 'ipv4/conf/eth0/rp_filter': '1'}, strict))
        for label, writes, said in cases:
            with self.subTest(label):
                self.reset()
                if said == strict:
                    self.windows_outside_lan()
                for name, value in writes.items():
                    write(name, value)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn(said, output)
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertNotIn(RESTART, self.kernel.calls)
                self.assertEqual(self.kernel.main_pid, pid)
                if 'rp_filter' in said:
                    # Reported only: ON never writes it, and stays unhealthy until it is changed.
                    self.assertEqual(result, 1)
                    self.assertIn(said, output)
                    for name, value in writes.items():
                        self.assertEqual((self.sysctl/name).read_text(), value + '\n')
                else:
                    self.assertEqual(result, 0, output)
                    self.assertEqual((self.sysctl/'ipv6/conf/xq-tun/disable_ipv6').read_text(), '1\n')
        # eth0 strict under all=2 (the host's default) is loose in effect, and so is not reported.
        for label, values in (('loose everywhere', ('2', '2')), ('off everywhere', ('0', '0')),
                              ('host defaults', ('2', '0')), ('eth0 strict, all loose', ('2', '1'))):
            with self.subTest(label):
                self.reset()
                self.windows_outside_lan()
                write('ipv4/conf/all/rp_filter', values[0])
                write('ipv4/conf/eth0/rp_filter', values[1])
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)
        # With Karing's host in a private range (WSL's NAT gateway always is), strict is no issue.
        for label, values in (('all strict', ('1', '0')), ('eth0 strict', ('0', '1')), ('both strict', ('1', '1'))):
            with self.subTest(label + ', Karing in a private range'):
                self.reset()
                write('ipv4/conf/all/rp_filter', values[0])
                write('ipv4/conf/eth0/rp_filter', values[1])
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)
                self.assertNotIn('rp_filter', output)
        with self.subTest('read by host'):
            self.reset()
            write('ipv4/conf/all/rp_filter', '1')
            issue = strict[len('检查异常：'):]
            for host, said in (('172.21.32.1', None), ('10.1.2.3', None), ('192.168.1.1', None),
                               ('198.18.0.1', issue), ('203.0.113.7', issue), (None, issue), ('not an address', issue)):
                self.assertEqual(self.g['rp_filter_issue']('eth0', host), said, host)
            self.assertEqual(self.g['rp_filter_issue']('eth0'), issue)

    def test_status_notes_what_the_private_ranges_mean_for_this_host(self):
        def notes(output):
            return [line[len('提示：'):] for line in output.splitlines() if line.startswith('提示：')]
        def bridge(name, local, prefix):
            self.kernel.other_addresses.append({'ifindex': 9, 'ifname': name, 'flags': ['UP'], 'addr_info': [
                {'family': 'inet', 'local': local, 'prefixlen': prefix, 'scope': 'global', 'label': name}]})
        outside = 'Windows 宿主机 198.18.0.1 不在私网范围内：Windows 发起的连接的回包会进入 TUN、被拒绝'
        forwarding = 'IPv4 转发已开启（例如 Docker）：容器和其他网络命名空间的流量与 DNS 不经代理（按设计）'
        with self.subTest('a host in the private ranges, its subnets inside them, no forwarding'):
            result, output = self.capture('status')
            self.assertEqual((result, notes(output)), (0, []), output)
        with self.subTest('Karing outside the private ranges'):
            self.windows_outside_lan()
            result, output = self.capture('status')
            self.assertEqual((result, notes(output)), (0, [outside]), output)
        with self.subTest('a subnet of this host outside them'):
            self.reset()
            bridge('docker0', '172.17.0.1', 16)         # Docker's default pool: inside 172.16.0.0/12
            bridge('br-lab', '100.64.3.1', 24)
            result, output = self.capture('status')
            self.assertEqual((result, notes(output)),
                             (0, ['100.64.3.0/24（br-lab）不在私网范围内：与它之间的回包和本机发起的连接会进入 TUN']), output)
        with self.subTest('forwarding on'):
            self.reset()
            (self.sysctl/'ipv4'/'ip_forward').write_text('1\n')
            result, output = self.capture('status')
            self.assertEqual((result, notes(output)), (0, [forwarding]), output)
        with self.subTest('none of them is an issue: an ON with all of them is healthy'):
            self.reset()
            self.windows_outside_lan()
            bridge('br-lab', '100.64.3.1', 24)
            (self.sysctl/'ipv4'/'ip_forward').write_text('1\n')
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertEqual(len(notes(output)), 3, output)
        with self.subTest('OFF: nothing to note'):
            self.capture('off')
            result, output = self.capture('status')
            self.assertEqual((result, notes(output)), (0, []), output)

    def test_a_file_is_replaced_on_disk_with_its_directory(self):
        synced = []
        class Synced(Euid):
            def fsync(self, descriptor):
                info = os.fstat(descriptor)
                synced.append(('directory' if stat.S_ISDIR(info.st_mode) else 'file', info.st_ino))
                return os.fsync(descriptor)
            def replace(self, source, target):
                synced.append(('replace', Path(target).name))
                return os.replace(source, target)
        self.g['os'] = Synced(os.geteuid())
        target = self.state_dir/'replaced'
        self.g['atomic'](target, 'new\n')
        # The data before the new name, the new name's directory after it.
        self.assertEqual([entry[0] for entry in synced], ['file', 'replace', 'directory'])
        self.assertEqual(synced[-1][1], os.stat(self.state_dir).st_ino)
        self.assertEqual((target.read_text(), stat.S_IMODE(os.stat(target).st_mode)), ('new\n', 0o600))
        self.assertEqual(sorted(os.listdir(self.state_dir)), sorted(['enabled', 'replaced', 'state.json']))

    # Routing table 20260: rules and the resident blackhole go in with the guard, before the core.

    def test_blackhole_goes_in_before_the_core_starts_and_outlives_it(self):
        self.make_off()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        calls = self.kernel.calls
        restart = calls.index(RESTART)
        rule_adds = [index for index, call in enumerate(calls) if call[2:4] == ('rule', 'add')]
        # IPv4: DNS by transport, the six private ranges, the TUN return, the core's UID, the TUN;
        # IPv6: DNS refused by transport, the three private ranges, the unreachable table.
        self.assertEqual(len(rule_adds), 11 + 6)
        self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))
        # Guard, then the blackhole and every rule, then the core; attach adds the TUN route only.
        self.assertLess(calls.index(('nft','-f','-')), calls.index(BLACKHOLE_REPLACE))
        self.assertLess(calls.index(BLACKHOLE_REPLACE), restart)
        self.assertLess(max(rule_adds), restart)
        self.assertLess(restart, calls.index(TUN_ROUTE_REPLACE))
        self.assertFalse([call for call in calls if call[:1] == ('ip',) and ('del' in call or 'flush' in call)])
        self.assertEqual(self.kernel.routes4, [TUN_ROUTE, BLACKHOLE_ROUTE])
        self.assertEqual(self.kernel.routes6, [UNREACHABLE_ROUTE])
        # The core goes: its TUN and route with it, while the blackhole stays.
        self.kernel.core = False
        self.kernel.tun_gone()
        self.assertEqual(self.kernel.routes4, [BLACKHOLE_ROUTE])
        self.assertEqual(self.g['route_issues'](self.load_state()), ['IPv4 默认路由未正确指向 TUN'])
        # systemd starts it again: attach puts back the TUN route and nothing else.
        self.started()
        self.kernel.calls.clear()
        self.attach()
        self.assertEqual(self.mutations(), [TUN_ROUTE_REPLACE])
        self.assertEqual(self.kernel.routes4, [TUN_ROUTE, BLACKHOLE_ROUTE])

    def test_repair_on_restores_rules_and_routes_in_place(self):
        drop_rule = self.drop_rule
        def legacy():
            # What the controllers before 2026-11-28 added at 18402, in both families.
            self.replace_rule('-4', 18402, dict(LEGACY_RULE))
            self.replace_rule('-6', 18402, dict(LEGACY_RULE))
        cases = (
            ('blackhole deleted', lambda: self.kernel.routes4.remove(BLACKHOLE_ROUTE),
             'IPv4 黑洞回退路由缺失（TUN 消失后 IPv4 不再失败关闭）', [BLACKHOLE_REPLACE]),
            ('TUN route deleted', lambda: self.kernel.routes4.remove(TUN_ROUTE),
             'IPv4 默认路由未正确指向 TUN', [TUN_ROUTE_REPLACE]),
            ('IPv6 unreachable deleted', lambda: self.kernel.routes6.clear(), 'IPv6 不可达路由缺失',
             [('ip','-6','route','replace','unreachable','default','metric','1024','table','20260')]),
            ('TUN return rule deleted', lambda: drop_rule('-4', 18400), 'TUN 返回路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18400','iif','xq-tun','lookup','main')]),
            ('core rule deleted', lambda: drop_rule('-4', 18401), '代理用户路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18401','uidrange','999-999','lookup','main')]),
            ('IPv4 TUN rule deleted', lambda: drop_rule('-4', 18402), 'IPv4 TUN 路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18402','iif','lo','lookup','20260')]),
            ('IPv6 rule deleted', lambda: drop_rule('-6', 18402), 'IPv6 阻断路由规则缺失或不匹配',
             [('ip','-6','rule','add','pref','18402','iif','lo','lookup','20260')]),
            ('IPv4 UDP DNS rule deleted', lambda: drop_rule('-4', 18388), 'IPv4 UDP DNS 路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18388','iif','lo','ipproto','udp','dport','53','lookup','20260')]),
            ('IPv6 TCP DNS rule deleted', lambda: drop_rule('-6', 18389), 'IPv6 TCP DNS 阻断规则缺失或不匹配',
             [('ip','-6','rule','add','pref','18389','iif','lo','ipproto','tcp','dport','53','unreachable')]),
            ('IPv4 private range deleted', lambda: drop_rule('-4', 18395),
             'IPv4 私网直连路由规则（255.255.255.255/32）缺失或不匹配',
             [('ip','-4','rule','add','pref','18395','iif','lo','to','255.255.255.255/32','lookup','main')]),
            ('IPv6 private range deleted', lambda: drop_rule('-6', 18391), 'IPv6 私网直连路由规则（fe80::/10）缺失或不匹配',
             [('ip','-6','rule','add','pref','18391','iif','lo','to','fe80::/10','lookup','main')]),
            # Upgraded while ON: the rule before 2026-11-28 is replaced in place, ours added first.
            ('the 18402 rules before 2026-11-28', legacy, 'IPv4 TUN 路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18402','iif','lo','lookup','20260'),
              ('ip','-4','rule','del','pref','18402','lookup','20260'),
              ('ip','-6','rule','add','pref','18402','iif','lo','lookup','20260'),
              ('ip','-6','rule','del','pref','18402','lookup','20260')]),
            ('table 20260 flushed', lambda: (self.kernel.routes4.clear(), self.kernel.routes6.clear()),
             'IPv4 黑洞回退路由缺失（TUN 消失后 IPv4 不再失败关闭）',
             [BLACKHOLE_REPLACE, ('ip','-6','route','replace','unreachable','default','metric','1024','table','20260'),
              TUN_ROUTE_REPLACE]),
        )
        for label, damage, said, repairs in cases:
            with self.subTest(label):
                self.reset()
                damage()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + said, output)
                self.kernel.calls.clear()
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                # The guard is reloaded as always; only the missing piece is added; the core is kept.
                self.assertEqual(self.mutations(), [('nft','-f','-')] * 2 + repairs)
                self.assertEqual(self.kernel.main_pid, pid)
                self.assertEqual(self.g['route_issues'](self.load_state()), [])
                self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))
                self.assertEqual(self.load_state()['phase'], 'active')

    def test_repair_on_restarts_the_core_only_for_what_a_restart_mends(self):
        def crashed():
            self.kernel.core = False
            self.kernel.tun_gone()
        def readdressed():
            self.kernel.tun_script = [([('172.30.255.5', 30)], True)]
        restarts = (('core not running', crashed),
                    ('TUN with another address', readdressed),
                    ('DNS entry not listening', lambda: self.kernel.listening.update({'-u': False})),
                    ('running core loaded another configuration', lambda: self.write_record(config_digest='0'*64)),
                    ('core binary replaced', lambda: self.core_binary.write_bytes(b'upgraded sing-box\n')),
                    ('core started by systemd before its unit had prepare', lambda: self.record.unlink()),
                    ('Windows gateway moved', lambda: self.kernel.main_routes.__setitem__(
                        0, {'dst':'default','gateway':'172.22.48.1','dev':'eth0'})))
        for label, fault in restarts:
            with self.subTest(label):
                self.reset()
                fault()
                if label == 'DNS entry not listening':
                    # Restarted, the core listens again.
                    self.kernel.on_stop = lambda: self.kernel.listening.update({'-u': True})
                    self.kernel.on_restart = lambda: (self.kernel.listening.update({'-u': True}),
                                                      self.original['attach']())
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                calls = self.kernel.calls
                self.assertEqual([call for call in calls if call == RESTART], [RESTART])
                self.assertLess(calls.index(RESET_FAILED), calls.index(RESTART))
                self.assertNotEqual(self.kernel.main_pid, pid)
        with self.subTest('a resolver without IPv4 DNS is reported, never restarted away'):
            self.reset()
            self.set_resolver(b'nameserver fd00::53\n')
            pid = self.kernel.main_pid
            result, output = self.capture('on')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）', output)
            self.assertNotIn(RESTART, self.kernel.calls)
            self.assertEqual(self.kernel.main_pid, pid)

    def test_on_clears_a_start_limit_before_it_starts_the_core(self):
        # Without reset-failed the simulated systemd refuses, as the real one does after StartLimitBurst
        # with a unit loaded before 2026-12-04 revision A; the unit has had no start limit since.
        self.kernel.start_limited = True
        self.assertEqual(self.kernel.run(given(RESTART), check=False).stderr, START_LIMIT_HIT)
        for prepare in ('clean OFF', 'stopped core while ON'):
            with self.subTest(prepare):
                self.reset()
                if prepare == 'clean OFF':
                    self.make_off()
                else:
                    self.kernel.core = False
                    self.kernel.tun_gone()
                self.kernel.start_limited = True
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                calls = self.kernel.calls
                self.assertLess(calls.index(RESET_FAILED), calls.index(RESTART))
                self.assertTrue(self.kernel.core)

    # Policy routing rules as the kernel keeps them.

    def test_the_fake_kernel_keeps_rules_as_the_kernel(self):
        # What ip -N -j printed in a user and network namespace of its own (OBSERVED_ADDS), byte for byte.
        def fresh():
            kernel = FakeKernel(str(self.conntrack), str(self.core_binary))
            kernel.rules4, kernel.rules6 = [dict(LOCAL_RULE), dict(MAIN_RULE), dict(DEFAULT_RULE)], \
                [dict(LOCAL_RULE), dict(MAIN_RULE)]
            kernel.devices, kernel.link_up = {'lo'}, False     # only lo there
            return kernel
        def ip(kernel, line, verb='add', check=True):
            family, *words = line.split()
            return kernel.run(['/usr/sbin/ip', family, 'rule', verb, *words], check=check)
        kernel = fresh()
        for line in OBSERVED_ADDS:
            ip(kernel, line)
        for family, observed in (('-4', OBSERVED4), ('-6', OBSERVED6)):
            listed = kernel.run(['/usr/sbin/ip', '-N', '-j', family, 'rule', 'show'])
            self.assertEqual(listed.stdout, observed + '\n', family)
        # Each delete as the kernel took it: the first rule all it names matches, the rest a wildcard.
        for adds, delete, code, left in OBSERVED_DELETES:
            with self.subTest(adds=adds, delete=delete):
                kernel = fresh()
                for line in adds:
                    ip(kernel, line)
                result = ip(kernel, delete, 'del', check=False)
                self.assertEqual(result.returncode, code)
                self.assertEqual(result.stderr, '' if code == 0 else 'RTNETLINK answers: No such file or directory')
                priority = int(delete.split()[2])
                self.assertEqual([rule for rule in kernel.listed_rules(delete.split()[0]) if rule['priority'] == priority],
                                 left)
        with self.subTest('add refuses only a rule exactly like one there is'):
            kernel = fresh()
            for line in ('-4 pref 18402 lookup 20260', '-4 pref 18402 iif lo lookup 20260'):
                ip(kernel, line)
            result = ip(kernel, '-4 pref 18402 iif lo lookup 20260', check=False)
            self.assertEqual((result.returncode, result.stderr), (2, 'RTNETLINK answers: File exists'))

    def test_the_rules_are_recognised_as_ip_shows_them(self):
        owned, legacy, wanted = self.g['owned_rule'], self.g['legacy_rule'], self.g['wanted_rule']
        s = self.state
        for family, rules in (('-4', RULES4), ('-6', RULES6)):
            ours = [rule for rule in rules if rule['priority'] not in (0, 32766, 32767)]
            self.assertEqual([rule['priority'] for rule in ours], list(self.g['RULE_ORDER'][family]))
            for rule in ours:
                with self.subTest(family=family, rule=rule):
                    self.assertTrue(owned(rule, s, family))
                    self.assertTrue(wanted(rule, s, family))
                    self.assertFalse(legacy(rule))
                    # Its selector names exactly what the rule is, and deletes nothing else (kernel_rule()).
                    words = self.g['rule_selector'](rule, family)
                    self.assertEqual(kernel_rule(family, ['pref', str(rule['priority']), *words]), rule)
            for rule in (LOCAL_RULE, MAIN_RULE, DEFAULT_RULE):
                self.assertFalse(owned(rule, s, family))
        # What iproute2 shows by name without -N, a host destination with its length, a port as text.
        for family, rule in (('-4', {'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'udp', 'dport': '53',
                                     'table': '20260'}),
                             ('-6', {'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'tcp', 'dport': 53,
                                     'action': 'unreachable'}),
                             ('-4', {'priority': 18395, 'src': 'all', 'dst': '255.255.255.255', 'dstlen': 32, 'iif': 'lo',
                                     'table': 'main'}),
                             ('-4', {'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'iif_detached': None,
                                     'table': '254'})):
            with self.subTest(family=family, rule=rule):
                self.assertTrue(owned(rule, s, family))
        # The rule at 18402 before 2026-11-28: ours (OFF deletes it), but not the one this version wants.
        self.assertTrue(owned(LEGACY_RULE, s, '-4') and owned(LEGACY_RULE, s, '-6') and legacy(LEGACY_RULE))
        self.assertFalse(wanted(LEGACY_RULE, s, '-4'))
        self.assertEqual(self.g['rule_selector'](LEGACY_RULE, '-4'), ('lookup', '20260'))
        # Someone else's: by shape, at our priorities.
        for family, rule in (
                ('-4', {'priority': 18402, 'src': 'all', 'iif': 'eth0', 'table': '20260'}),
                ('-4', {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '254'}),
                ('-4', {'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-6', 'dport': 53, 'table': '20260'}),
                ('-4', {'priority': 18388, 'src': 'all', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '20260'}),
                ('-4', {'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-6', 'dport': 53, 'action': '7'}),
                ('-6', {'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '20260'}),
                ('-6', {'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'action': '6'}),
                ('-4', {'priority': 18390, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 8, 'table': '254'}),
                ('-4', {'priority': 18390, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 9, 'iif': 'lo', 'table': '254'}),
                ('-4', {'priority': 18391, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 8, 'iif': 'lo', 'table': '254'}),
                ('-4', {'priority': 18395, 'src': 'all', 'dst': '255.255.255.255', 'dstlen': 24, 'iif': 'lo', 'table': '254'}),
                ('-4', {'priority': 18395, 'src': 'all', 'dst': 'not an address', 'iif': 'lo', 'table': '254'}),
                ('-6', {'priority': 18393, 'src': 'all', 'dst': 'fc00::', 'dstlen': 7, 'iif': 'lo', 'table': '254'}),
                ('-6', {'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'table': '254'})):
            with self.subTest(family=family, foreign=rule):
                self.assertFalse(owned(rule, s, family))

    def test_on_replaces_the_rule_before_2026_11_28_and_attach_never_does(self):
        def legacy(*order):
            for family in ('-4', '-6'):
                self.replace_rule(family, 18402, *[dict(LEGACY_RULE) if rule is LEGACY_RULE else dict(rule)
                                                   for rule in order])
        new4 = RULES4[11]
        with self.subTest('attach, without the lock, refuses it and changes nothing'):
            # Upgraded while ON; systemd restarts the core before xq_proxyon ran.
            legacy(LEGACY_RULE)
            self.started()
            self.kernel.calls.clear()
            with self.assertRaises(RuntimeError) as caught:
                self.attach()
            self.assertEqual(str(caught.exception), '策略路由优先级 18402（-4）上仍是上一版本的规则（不限入口设备）；'
                                                    'guard 保留，拒绝附加路由。请执行 xq_proxyon 替换它')
            self.assertEqual(self.mutations(), [])
            self.assertNotIn(TUN_ROUTE, self.kernel.routes4)
            self.assertIs(self.read_record()['loaded'], False)
        with self.subTest('ON adds ours first, then deletes it by its own selector'):
            self.reset()
            legacy(LEGACY_RULE)
            self.kernel.calls.clear()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            changes = [call for call in self.mutations() if call[2:3] == ('rule',)]
            self.assertEqual(changes, [('ip','-4','rule','add','pref','18402','iif','lo','lookup','20260'),
                                       ('ip','-4','rule','del','pref','18402','lookup','20260'),
                                       ('ip','-6','rule','add','pref','18402','iif','lo','lookup','20260'),
                                       ('ip','-6','rule','del','pref','18402','lookup','20260')])
            self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))
        with self.subTest('an ON stopped between the two: the next one deletes what is left'):
            self.reset()
            legacy(LEGACY_RULE, new4)
            self.kernel.calls.clear()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertEqual([call for call in self.mutations() if call[2:3] == ('rule',)],
                             [('ip','-4','rule','del','pref','18402','lookup','20260'),
                              ('ip','-6','rule','del','pref','18402','lookup','20260')])
            self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))
        with self.subTest('behind ours its selector would take ours: refused, nothing changed'):
            self.reset()
            legacy(new4, LEGACY_RULE)
            rules = copy.deepcopy((self.kernel.rules4, self.kernel.rules6))
            self.kernel.calls.clear()
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), '策略路由优先级 18402（-4）上，上一版本的规则排在本功能的规则之后，'
                                                    '无法只删除它；guard 保留，拒绝覆盖。请执行 xq_proxyoff 删除两者，'
                                                    '再执行 xq_proxyon')
            self.assertEqual((self.kernel.rules4, self.kernel.rules6), rules)
            self.assertTrue(self.kernel.guard)
            # As it says: OFF deletes both, and ON starts again.
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))

    def test_a_rule_that_is_not_ours_after_the_change_refuses(self):
        # What ON has changed is listed again and has to be exactly this feature's rules: here someone else
        # adds a rule at the priority ON has just added ours at, or the kernel keeps another rule than the one
        # asked for (a kernel that does not know the transport and port selectors leaves them out). A first
        # ON is refused with the guard kept and its phase still starting, before any core starts.
        def after_adding(family, priority, then):
            """ip rule add as the kernel takes it, and then() once ours at priority is in."""
            change = self.kernel.change_rule
            def racing(rule_family, action, words):
                result = change(rule_family, action, words)
                if (rule_family, action, tuple(words[:2])) == (family, 'add', ('pref', str(priority))):
                    then()
                return result
            self.kernel.change_rule = racing
        for family, priority, then in (
                ('-4', 18388, lambda: self.add_rules('-4', {'priority': 18388, 'src': 'all', 'iif': 'eth0',
                                                            'table': '254'})),
                ('-6', 18389, lambda: self.replace_rule('-6', 18389, {'priority': 18389, 'src': 'all', 'iif': 'lo',
                                                                      'action': '7'}))):
            with self.subTest(family=family, priority=priority):
                self.reset()
                self.make_off()
                after_adding(family, priority, then)
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('on')
                self.assertEqual(str(caught.exception), f'策略路由优先级 {priority}（{family}）改动后不是本功能的规则；guard 保留')
                self.assertTrue(self.kernel.guard)
                self.assertEqual(self.load_state()['phase'], 'starting')
                self.assertNotIn(RESTART, self.kernel.calls)

    def test_every_rule_is_judged_before_the_first_is_changed(self):
        # Someone else's rule at the last reserved priority: ON refuses before it adds any.
        self.drop_rule('-4', 18388)
        self.drop_rule('-6', 18402)
        foreign = {'priority': 18402, 'src': 'all', 'iif': 'eth0', 'table': '20260'}
        self.add_rules('-6', foreign)
        self.kernel.calls.clear()
        with self.assertRaises(RuntimeError) as caught:
            self.capture('on')
        self.assertEqual(str(caught.exception), '策略路由优先级 18402（-6）已有不属于本功能或被改动的规则；guard 保留，拒绝覆盖')
        self.assertFalse([call for call in self.mutations() if call[2:3] == ('rule',)])
        self.assertNotIn(RULES4[1], self.kernel.rules4)

    def test_on_replaces_only_its_own_rule_for_a_changed_core_uid(self):
        # The service account was recreated with another UID: the old rule is ours and goes.
        self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=998))
        # The running core still has the old UID; the one systemd starts next has the new one.
        def restarted_as_998():
            self.kernel.listener_uid = 998
            self.original['attach']()
        self.kernel.on_restart = restarted_as_998
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual([rule for rule in self.kernel.rules4 if rule['priority'] == 18401],
                         [{'priority': 18401, 'src': 'all', 'uid_start': 998, 'uid_end': 998, 'table': '254'}])
        self.assertIn(RESTART, self.kernel.calls)
        # A rule at 18401 that is not ours is never overwritten.
        self.reset()
        foreign = {'priority': 18401, 'src': 'all', 'uid_start': 1000, 'uid_end': 1000, 'table': '254'}
        self.replace_rule('-4', 18401, foreign)
        with self.assertRaisesRegex(RuntimeError, re.escape('策略路由优先级 18401（-4）已有不属于本功能或被改动的规则；'
                                                            'guard 保留，拒绝覆盖')):
            self.capture('on')
        self.assertIn(foreign, self.kernel.rules4)
        self.assertTrue(self.kernel.guard)

    def test_status_says_what_the_loaded_guard_does_with_dns(self):
        """The record says the full guard is loaded; the DNS line follows what the kernel holds."""
        listing = ('nft','--stateless','list','table','inet','xq_proxy')
        def block_only():
            # Loaded by something else than an ON that recorded it (an OFF's first step, by hand).
            self.kernel.table = self.g['guard_text'](self.state, dns_active=False)
        def deleted():
            self.kernel.guard, self.kernel.table = False, ''
        def edited():
            self.kernel.table = self.kernel.table.replace('oifname "lo" counter accept', 'oifname "lo" accept')
        def unlistable():
            edited()
            listed = []
            def second_listing_fails(args, data):
                if args == listing:
                    listed.append(args)
                    if len(listed) == 2:
                        raise RuntimeError(' '.join(args) + ': Error: cache initialization failed: Device or resource busy')
            self.kernel.on_call = second_listing_fails
        cases = (
            ('the full guard on record', lambda: None, DNS_TAKEOVER),
            ('the block-only form loaded instead', block_only,
             'DNS 接管：未生效（已加载的防直连规则与记录不符，其中没有 DNS 改写链 dns_nat_output：'
             '新 DNS 不会被改写到 127.0.0.1:40）'),
            ('the table deleted', deleted, 'DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）'),
            ('a rule edited, the DNS chain still there', edited,
             'DNS 接管：未知（已加载的防直连规则与记录不符；其中有 DNS 改写链 dns_nat_output，但无法确认它改写到哪里）'),
            ('edited, and it cannot be listed again', unlistable,
             'DNS 接管：未知（已加载的防直连规则与记录不符，且无法列出）'))
        for label, change, said in cases:
            with self.subTest(label):
                self.reset()
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 0 if label == 'the full guard on record' else 1, output)
                self.assertEqual([line for line in output.splitlines() if line.startswith('DNS 接管：')], [said])
                self.kernel.on_call = None

    # The record of the loaded guard is bound to the rules this version generates.

    def test_guard_of_another_controller_version_is_reported_and_reloaded_in_place(self):
        def newer_rules():
            # This controller now generates other rules than the ones still loaded.
            older = self.original['guard_text']
            self.g['guard_text'] = lambda s, dns_active=True: older(s, dns_active).replace(
                'chain output {', 'chain output {\n        # newer revision', 1)
        cases = (('state written before guard_source existed', lambda: self.state.pop('guard_source')),
                 ('controller upgraded, older rules still loaded', newer_rules))
        for label, change in cases:
            with self.subTest(label):
                self.reset()
                change()
                self.save(self.state)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                                 ['检查异常：' + STALE_GUARD])
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertNotIn(RESTART, self.kernel.calls)
                self.assertEqual(self.kernel.main_pid, pid)
                self.assertEqual(self.kernel.table, self.g['guard_text'](self.load_state()))
                state = self.load_state()
                self.assertEqual(state['guard_source'], sha256(self.kernel.table + state['guard_digest']))
        for from_boot in (False, True):
            with self.subTest('never in the way of OFF', boot=from_boot):
                self.reset()
                self.state.pop('guard_source')
                self.save(self.state)
                result, output = self.capture('off', from_boot=from_boot)
                self.assertEqual(result, 0, output)
                self.assertFalse(self.kernel.guard)
                self.assertFalse(self.enabled.exists())

    # OFF and boot-off.

    def test_off_restores_stale_managed_dns_without_marker_or_guard(self):
        self.make_off()
        self.set_resolver(self.managed)
        result, output = self.capture('off')
        self.assertEqual(result,0,output)
        self.assertTrue(self.resolv.is_symlink())
        self.assertEqual(os.readlink(self.resolv),str(self.wsl))

    def test_repeated_off_preserves_user_dns(self):
        self.make_off()
        self.set_resolver(self.managed)
        self.capture('off')
        edited = b'nameserver 9.9.9.9\nsearch my.example\n'
        self.set_resolver(edited)
        result, output = self.capture('off')
        self.assertEqual(result,0,output)
        self.assertEqual(self.resolv.read_bytes(),edited)
        self.assertFalse(self.resolv.is_symlink())

    def test_route_only_off_cleanup_preserves_nonmanaged_dns(self):
        self.make_off()
        edited = b'nameserver 9.9.9.9\nsearch changed.example\n'
        self.set_resolver(edited)
        self.add_rules('-4', LEGACY_RULE)
        self.kernel.routes4 = [{'dst':'default','dev':'xq-tun'}]
        result, output = self.capture('off')
        self.assertEqual(result,0,output)
        self.assertEqual(self.resolv.read_bytes(),edited)
        self.assertFalse(any(r.get('priority')==18402 for r in self.kernel.rules4))
        # Nothing was translated since the last clean OFF: the mappings are only listed, and none deleted.
        self.assertEqual({call[1] for call in self.conntrack_calls()}, {'-L'})

    def test_off_invalid_restore_retains_running_core_and_guard(self):
        self.state['resolver_before'] = self.file_snapshot(self.managed)
        self.save(self.state)
        self.wsl.write_bytes(self.managed)
        with self.assertRaisesRegex(RuntimeError, '原 DNS 备份无效'):
            self.capture('off')
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.kernel.core)
        self.assertTrue(self.kernel.guard)
        self.assertNotIn(('systemctl','stop','xq-proxy.service'),self.kernel.calls)
        self.assertNotIn(('nft','delete','table','inet','xq_proxy'),self.kernel.calls)
        # The DNS shutdown stage has not started either.
        self.assertEqual(self.kernel.loads,[])
        self.assertEqual(self.conntrack_calls(),[])
        self.assertEqual(self.load_state()['phase'],'active')

    def test_off_stops_new_dns_before_core_and_removes_owned_mappings(self):
        observed = []
        self.kernel.on_stop = lambda: observed.append(
            (self.enabled.exists(), self.load_state()['phase'], 'dns_nat_output' in chains(self.kernel.table),
             self.record.exists()))
        self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
        before = self.resolver_identity()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertNotIn('DNS 接管', output)
        self.assertEqual(self.probes, [])
        calls = self.kernel.calls
        delete = (str(self.conntrack), *CONNTRACK_DELETE)
        first_route_delete = ('ip','-4','rule','del','pref','18388','iif','lo','ipproto','udp','dport','53','lookup','20260')
        steps = [calls.index(step) for step in (('nft','-f','-'), ('systemctl','stop','xq-proxy.service'), delete,
                                                first_route_delete, ('nft','delete','table','inet','xq_proxy'))]
        self.assertEqual(steps, sorted(steps))
        # Every rule and route of this feature is gone, the resident blackhole included.
        self.assertEqual(self.kernel.rules4, [LOCAL_RULE, MAIN_RULE, DEFAULT_RULE])
        self.assertEqual(self.kernel.rules6, [LOCAL_RULE, MAIN_RULE])
        self.assertEqual((self.kernel.routes4, self.kernel.routes6), ([], []))
        # When the core stops, systemd cannot restart it and no new DNS is translated; the record of
        # its start goes once it has stopped.
        self.assertEqual(observed, [(False, 'disabling', False, True)])
        self.assertFalse(self.record.exists())
        self.assertIn('meta skuid != 999 meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
                      'counter reject with icmpx type admin-prohibited', chains(self.kernel.loads[0])['dns_zone_output'])
        # Only this feature's mappings are deleted; the host conntrack table is never flushed.
        # They are listed, deleted, and shown to be gone by listing again. Once the guard is gone
        # the zone is listed for what else of this feature is left (nothing here); the status of
        # the completed OFF then lists what is left of the mappings and what would keep an ON
        # from the zone: nothing.
        mappings, zone = (str(self.conntrack), *CONNTRACK_MAPPINGS), (str(self.conntrack), *ZONE_LIST)
        self.assertEqual(self.conntrack_calls(), [mappings, delete, mappings, zone, mappings, zone])
        self.assertLess(calls.index(('nft','delete','table','inet','xq_proxy')), calls.index(zone))
        self.assertEqual(self.kernel.zone_entries, [])
        self.assertEqual(self.resolver_identity(), before)
        state = self.load_state()
        self.assertEqual((state['phase'], state['dns_active'], state['dns_zone'], state['dns_mark']),
                         ('off', False, 20262, DNS_MARK))
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.runtime.exists())
        self.assertFalse(self.kernel.guard)
        self.assertEqual(self.syslog.records,
                         [(syslog.LOG_INFO, 'off completed: owned DNS mappings, routes and guard removed' + OFF_DONE + '; '
                                            + CONTROLLER_ID)])

    def test_off_leaves_rewritten_resolver_untouched(self):
        # WSL regenerated resolv.conf as a regular file while ON; it is not ours to restore.
        self.set_resolver(b'# generated by WSL\nnameserver 10.255.255.254\n')
        before = self.resolver_identity()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), before)

    def test_off_without_conntrack_refuses_before_any_change(self):
        self.conntrack.unlink()
        before = self.world()
        with self.assertRaisesRegex(RuntimeError, re.escape(NEED_CONNTRACK)):
            self.capture('off')
        self.assertEqual(self.kernel.calls, [CORE_STATE_SHOW, ('nft','-j','list','tables')])
        self.assertEqual(self.world(), before)

    def test_off_conntrack_failure_keeps_guard_and_resumes(self):
        for code, stderr in ((2, 'conntrack v1.4.8 (conntrack-tools): Operation failed: invalid parameters'),
                             (1, 'conntrack v1.4.8 (conntrack-tools): Operation not permitted')):
            with self.subTest(code=code, stderr=stderr):
                self.reset()
                self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
                self.kernel.delete_error = (code, stderr + '\n')
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('off')
                # Three deletes that removed nothing, and the count that is left.
                self.assertEqual(str(caught.exception),
                                 '清理本功能 DNS conntrack 失败：删除 3 次后仍有 1 条映射；guard 保留：' + stderr)
                self.assertEqual(self.conntrack_calls().count((str(self.conntrack), *CONNTRACK_DELETE)), 3)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                # Routes and rules are removed only after the mappings are shown to be gone.
                self.assertFalse([call for call in self.kernel.calls if call[:1] == ('ip',) and 'del' in call])
                self.assertFalse(self.enabled.exists())
                self.assertEqual(self.load_state()['phase'], 'disabling')
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('OFF，但存在残留配置', output)
                self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
                # A rerun resumes the cleanup once conntrack works.
                self.kernel.delete_error = None
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertFalse(self.kernel.guard)
                self.assertEqual(self.load_state()['phase'], 'off')

    def test_dns_mapping_deletes_are_judged_by_listing_again(self):
        delete, mappings = (str(self.conntrack), *CONNTRACK_DELETE), (str(self.conntrack), *CONNTRACK_MAPPINGS)
        # Not ours: a flow in the zone with neither mark nor entry is never deleted.
        other = FOREIGN_FLOW
        def deletes():
            return self.conntrack_calls().count(delete)
        with self.subTest('conntrack before 1.4.8 stops at an entry already gone: deletes repeat'):
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 4 + [other]
            self.kernel.delete_stops = [1, 2]
            result, output = self.capture('off')
            # Complete, but the flow that is not ours keeps the next ON from the zone: status says so,
            # and so does the OFF, which has not failed for it.
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertIn('检查异常：' + FOREIGN_IN_ZONE.format(1), output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
            self.assertEqual(deletes(), 3)
            self.assertEqual([call for call in self.conntrack_calls() if '-D' in call], [delete] * 3)
            self.assertEqual(self.kernel.zone_entries, [other])
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'off')
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_WARNING, 'off completed: ' + ZONE_KEEPS_ON + CONTROLLER_ID))
        with self.subTest('words of its own and a failing exit status: the listing decides'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 2
            self.kernel.delete_result = (1, 'conntrack v1.4.7 (conntrack-tools): Operation failed: Device or resource busy\n')
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(self.conntrack_calls()[:3], [mappings, delete, mappings])
            self.assertEqual(deletes(), 1)
        with self.subTest('progress resets the count of deletes that removed nothing'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 3
            self.kernel.delete_stops = [0, 0, 1, 0, 0, 1, 0, 0]
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(deletes(), 9)
        def many_stopping_early():
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 60
            self.kernel.delete_stops = [1] * 60
        def coming_back():
            # Something else keeps marking flows: each complete delete is followed by a new one.
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            self.kernel.on_delete = lambda: self.kernel.zone_entries.append(ZONE_ENTRY.format(mark=DNS_MARK))
        for label, prepare, attempts, left, detail in (
                ('a total limit, even while every delete makes progress', many_stopping_early, 50, 10, DELETE_STOPPED),
                ('mappings that keep coming back', coming_back, 3, 1,
                 'conntrack v1.4.8 (conntrack-tools): 1 flow entries have been deleted.')):
            with self.subTest(label):
                self.reset()
                prepare()
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('off')
                # The count that is left, truthfully, and the guard of the shutdown stage stays.
                self.assertEqual(str(caught.exception), f'清理本功能 DNS conntrack 失败：删除 {attempts} 次后仍有 '
                                                        f'{left} 条映射；guard 保留：' + detail)
                self.assertEqual(deletes(), attempts)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                self.assertFalse([call for call in self.kernel.calls if call[:1] == ('ip',) and 'del' in call])
                self.kernel.on_delete = None
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('代理状态：OFF，但存在残留配置', output)
                self.assertIn(f'检查异常：OFF 状态仍有 {len(self.kernel.zone_entries)} 条本功能 DNS 映射', output)
                # The OFF that is suggested finishes.
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('a listing that fails after a delete is no success'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            self.kernel.mapping_list_errors = [None, 'conntrack v1.4.8 (conntrack-tools): Operation not permitted']
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertEqual(str(caught.exception),
                             '无法列出本功能 DNS conntrack 映射：conntrack v1.4.8 (conntrack-tools): Operation not permitted')
            self.assertTrue(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'disabling')
        with self.subTest('nothing listed, nothing deleted'):
            self.reset()
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(deletes(), 0)

    def test_boot_off_does_not_stop_own_unit(self):
        result, output = self.capture('off',from_boot=True)
        self.assertEqual(result,0,output)
        self.assertNotIn(('systemctl','stop','xq-proxy-boot.service'),self.kernel.calls)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed' + OFF_DONE + '; '
                                           + CONTROLLER_ID))

    def test_boot_off_after_terminated_on_session_needs_conntrack(self):
        # wsl --terminate while ON: flag and state persist, kernel state is gone.
        self.kernel.clear()
        self.conntrack.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, re.escape(NEED_CONNTRACK)):
            self.capture('off', from_boot=True)
        self.assertTrue(self.enabled.exists())
        self.conntrack.chmod(0o755)
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        # The mappings are listed (a new boot has none, so nothing is deleted), and the zone for
        # anything else of this feature (none either); then the status of the completed OFF lists
        # both again: none.
        self.assertEqual(self.conntrack_calls(),
                         [(str(self.conntrack), *CONNTRACK_MAPPINGS), (str(self.conntrack), *ZONE_LIST)] * 2)
        self.assertEqual(self.kernel.loads, [])
        self.assertFalse(self.enabled.exists())
        self.assertEqual(self.load_state()['phase'], 'off')

    def test_completion_events_name_the_controller_by_its_own_file(self):
        # What the upgrade guide tells to look for after a restart of the distribution: the first
        # 12 hex digits of the sha256 of the controller file that ran.
        own = 'controller ' + sha256(CONTROLLER.read_bytes())[:12]
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed' + OFF_DONE + '; ' + own))
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + own))
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'off completed: owned DNS mappings, routes and guard removed' + OFF_DONE + '; ' + own))
        # Read from its file when the event is written: another file, another name; none, unknown.
        other = self.root/'another-revision'
        other.write_bytes(CONTROLLER.read_bytes() + b'# another revision\n')
        self.g['__file__'] = str(other)
        self.assertEqual(self.g['controller_identity'](), 'controller ' + sha256(other.read_bytes())[:12])
        other.unlink()
        self.assertEqual(self.g['controller_identity'](), 'controller unknown')

    def test_off_leaves_the_boot_unit_alone(self):
        # Stopped, xq-proxy-boot.service would be started again by the next start of
        # multi-user.target (isolate, systemctl default), in the middle of whatever ON is up then.
        for from_boot in (False, True):
            with self.subTest(boot=from_boot):
                self.reset()
                result, output = self.capture('off', from_boot=from_boot)
                self.assertEqual(result, 0, output)
                self.assertEqual([call for call in self.kernel.calls if 'xq-proxy-boot.service' in call], [])

    def boot_off_as_systemd(self):
        """xq-proxy-boot.service's ExecStart: the real main() and __main__ block, as root."""
        self.g['os'] = Euid(0)
        return self.run_entry(None, argv=['xq-proxyctl', 'boot-off'])

    def test_boot_off_resets_the_switch_only_while_the_system_starts(self):
        done = (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed' + OFF_DONE + '; ' + CONTROLLER_ID)
        for state in ('initializing', 'starting'):
            with self.subTest(state):
                self.reset()
                self.kernel.system_state = state
                code, out, err = self.boot_off_as_systemd()
                self.assertEqual((code, err), (0, ''))
                self.assertIn('代理状态：已关闭（恢复原网络）', out)
                self.assertIn(SYSTEM_STATE, self.kernel.calls)
                self.assertFalse(self.enabled.exists())
                self.assertFalse(self.kernel.guard)
                self.assertEqual(self.syslog.records[-1], done)
        # Started again later (a start of multi-user.target after the unit was stopped, or by hand):
        # the switch is someone's choice by now. Nothing changes; the failure names the way to OFF.
        for state in ('running', 'degraded', 'maintenance', 'stopping'):
            with self.subTest(state):
                self.reset()
                self.kernel.system_state = state
                with contextlib.redirect_stdout(io.StringIO()):
                    self.as_root('status')      # the control lock as any command before leaves it
                self.kernel.calls.clear()
                before = self.world()
                code, out, err = self.boot_off_as_systemd()
                refused = (f'xq-proxy-boot.service 只在系统启动过程中把代理复位为 OFF；现在 systemd 的 SystemState 是 {state}，'
                           '不在启动过程中，没有改动任何配置。要关闭代理请执行 xq_proxyoff')
                self.assertEqual((code, out), (1, ''))
                self.assertEqual(err, 'xq-proxy: ' + refused + '\n未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。\n')
                self.assertEqual(self.world(), before)
                self.assertEqual(self.mutations(), [])
                self.assertEqual(self.syslog.records[-2:], [
                    (syslog.LOG_WARNING, f'boot-off refused: systemd SystemState is {state}, not starting up; nothing changed'),
                    (syslog.LOG_ERR, 'controller failed: ' + refused)])
                self.assertTrue(self.enabled.exists())
                self.assertTrue(self.kernel.core)
        # What cannot be read keeps nothing from a reset: OFF is what a start is to give. Nor does a
        # systemctl that gives no answer in time (run() raises), or that cannot be run at all.
        for label, unread in (
                ('systemctl fails', (1, 'Failed to connect to bus: No such file or directory')),
                ('systemctl does not answer in time', subprocess.TimeoutExpired(given(SYSTEM_STATE), 35)),
                ('no systemctl to run', FileNotFoundError(errno.ENOENT, 'No such file or directory', '/usr/bin/systemctl'))):
            with self.subTest('SystemState cannot be read: ' + label):
                self.reset()
                self.kernel.system_state = unread
                code, out, err = self.boot_off_as_systemd()
                self.assertEqual((code, err), (0, ''))
                self.assertIn('代理状态：已关闭（恢复原网络）', out)
                self.assertFalse(self.enabled.exists())
                self.assertFalse(self.kernel.guard)
                self.assertIn((syslog.LOG_WARNING, 'boot-off: systemd SystemState cannot be read; resetting to OFF as at a start'),
                              self.syslog.records)
                self.assertEqual(self.syslog.records[-1], done)
                self.assertEqual(self.g['system_state'](), None)

    def test_boot_off_after_clean_off_does_not_need_conntrack(self):
        self.make_off()
        self.conntrack.unlink()
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.conntrack_calls(), [])

    def test_off_and_boot_off_on_a_kernel_booted_without_ipv6(self):
        # ipv6.disable=1: no IPv6 sysctls at all, and ip cannot list an IPv6 rule or route.
        self.make_off()
        shutil.rmtree(self.sysctl/'ipv6')
        self.kernel.no_ipv6 = True
        for from_boot in (True, False):
            with self.subTest(boot=from_boot):
                self.kernel.calls.clear()
                result, output = self.capture('off', from_boot=from_boot)
                self.assertEqual(result, 0, output)
                self.assertIn('代理状态：已关闭（恢复原网络）', output)
                self.assertFalse([call for call in self.kernel.calls if call[:1] == ('ip',) and '-6' in call])
        # ON still refuses there before its first change, as it always has.
        self.kernel.calls.clear()
        self.syslog.records.clear()
        self.assert_clean_on_refused('/usr/sbin/ip -N -j -6 rule show: RTNETLINK answers: Address family not supported by protocol')

    # OFF removes this feature's own rules and routes only, and shows each one gone.

    def test_off_removes_only_its_own_rules_and_routes(self):
        # Someone else's, behind ours: a source prefix more, another UID, another transport for the
        # priority, another table for a private range, a DNS lookup where IPv6 refuses, IPv6 priorities
        # we never use, and routes in our table that are not ours.
        foreign4 = [{'priority': 18389, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '20260'},
                    {'priority': 18390, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 8, 'iif': 'lo', 'table': '20260'},
                    {'priority': 18401, 'src': 'all', 'uid_start': 1000, 'uid_end': 1000, 'table': '254'},
                    {'priority': 18402, 'src': '192.0.2.0', 'srclen': 24, 'table': '20260'}]
        foreign6 = [{'priority': 18388, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '20260'},
                    {'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'table': '254'},
                    {'priority': 18401, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': '254'}]
        foreign_routes = [{'dst': 'default', 'dev': 'eth9', 'metric': 5, 'flags': []},
                          {'type': 'blackhole', 'dst': 'default', 'metric': 7, 'flags': []}]
        self.add_rules('-4', *foreign4)
        self.add_rules('-6', *foreign6)
        self.kernel.routes4 += copy.deepcopy(foreign_routes)
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertEqual(self.kernel.rules4, [LOCAL_RULE, *foreign4, MAIN_RULE, DEFAULT_RULE])
        self.assertEqual(self.kernel.rules6, [LOCAL_RULE, *foreign6, MAIN_RULE])
        self.assertEqual(sorted(self.kernel.routes4, key=str), sorted(foreign_routes, key=str))
        self.assertEqual(self.kernel.routes6, [])
        # Each delete names exactly the object of ours it removes (the TUN route left with the core).
        lan4 = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '224.0.0.0/4', '255.255.255.255/32')
        self.assertEqual([call for call in self.kernel.calls if call[:1] == ('ip',) and 'del' in call], [
            ('ip','-4','rule','del','pref','18388','iif','lo','ipproto','udp','dport','53','lookup','20260'),
            ('ip','-4','rule','del','pref','18389','iif','lo','ipproto','tcp','dport','53','lookup','20260'),
            *(('ip','-4','rule','del','pref',str(18390 + index),'iif','lo','to',lan,'lookup','main')
              for index, lan in enumerate(lan4)),
            ('ip','-4','rule','del','pref','18400','iif','xq-tun','lookup','main'),
            ('ip','-4','rule','del','pref','18401','uidrange','999-999','lookup','main'),
            ('ip','-4','rule','del','pref','18402','iif','lo','lookup','20260'),
            ('ip','-4','route','del','blackhole','default','metric','32760','table','20260'),
            ('ip','-6','rule','del','pref','18388','iif','lo','ipproto','udp','dport','53','unreachable'),
            ('ip','-6','rule','del','pref','18389','iif','lo','ipproto','tcp','dport','53','unreachable'),
            ('ip','-6','rule','del','pref','18390','iif','lo','to','fc00::/7','lookup','main'),
            ('ip','-6','rule','del','pref','18391','iif','lo','to','fe80::/10','lookup','main'),
            ('ip','-6','rule','del','pref','18392','iif','lo','to','ff00::/8','lookup','main'),
            ('ip','-6','rule','del','pref','18402','iif','lo','lookup','20260'),
            ('ip','-6','route','del','unreachable','default','metric','1024','table','20260')])
        # A repeated OFF finds nothing of ours: no rule, route or ruleset change.
        self.kernel.calls.clear()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual([call for call in self.mutations() if call[0] in ('ip', 'nft')], [])
        # What is left is someone else's: no residue, but a first ON refuses over it as before, naming
        # the priorities (of the first family that has any) and the reserved ones.
        self.kernel.calls.clear()
        self.syslog.records.clear()
        self.assert_clean_on_refused('Reserved policy routing priority is already in use '
                                     '(-4: 18389, 18390, 18401, 18402; reserved: 18388–18395, 18400–18402)')
        with self.subTest('IPv6 alone'):
            self.kernel.rules4 = copy.deepcopy([LOCAL_RULE, MAIN_RULE, DEFAULT_RULE])
            self.kernel.routes4 = []
            self.kernel.calls.clear()
            self.syslog.records.clear()
            # 18400 and 18401 are reserved for IPv4 only.
            self.assert_clean_on_refused('Reserved policy routing priority is already in use '
                                         '(-6: 18388; reserved: 18388–18392, 18402)')

    def test_off_past_a_foreign_rule_of_the_same_priority(self):
        # Someone else's rule ahead of ours at 18402. The kernel deletes the first rule that a
        # selector matches and takes what it leaves out as a wildcard.
        ours = {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'}
        other_table = {'priority': 18402, 'src': '192.0.2.0', 'srclen': 24, 'table': '254'}
        # One our selector also matches: a mark more (which ip rule add compares, so it adds both).
        same_table = {'priority': 18402, 'src': 'all', 'fwmark': '0x1', 'iif': 'lo', 'table': '20260'}
        with self.subTest('their selector differs: ours is deleted past it'):
            self.replace_rule('-4', 18402, dict(other_table), dict(ours))
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual([r for r in self.kernel.rules4 if r['priority'] == 18402], [other_table])
        with self.subTest('ours would match theirs first: ours stays, theirs too, and OFF says why'):
            self.reset()
            self.replace_rule('-4', 18402, dict(same_table), dict(ours))
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertEqual(str(caught.exception),
                             '本功能的 -4 策略路由删除失败；guard 保留：优先级 18402 上排在本功能规则之前的另一条规则'
                             '也符合它的删除条件，删除会先删掉那一条；请先移走那条规则')
            self.assertEqual([r for r in self.kernel.rules4 if r['priority'] == 18402], [same_table, ours])
            self.assertNotIn(('ip','-4','rule','del','pref','18402','iif','lo','lookup','20260'), self.kernel.calls)
            self.assertTrue(self.kernel.guard)
            # Theirs moved away, the repeated OFF finishes.
            self.kernel.rules4.remove(same_table)
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertFalse([r for r in self.kernel.rules4 if r['priority'] == 18402])
        with self.subTest('a private range of theirs with a mark more, ahead of ours'):
            # Observed: our delete takes theirs (OBSERVED_DELETES); OFF leaves both and says why.
            self.reset()
            theirs = {'priority': 18390, 'src': 'all', 'dst': '10.0.0.0', 'dstlen': 8, 'fwmark': '0x1', 'iif': 'lo',
                      'table': '254'}
            self.replace_rule('-4', 18390, dict(theirs), dict(RULES4[3]))
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertIn('优先级 18390 上排在本功能规则之前的另一条规则也符合它的删除条件', str(caught.exception))
            self.assertEqual([r for r in self.kernel.rules4 if r['priority'] == 18390], [theirs, RULES4[3]])
        for label, order in (('the rule before 2026-11-28 ahead of ours', (LEGACY_RULE, ours)),
                             ('the rule before 2026-11-28 behind ours', (ours, LEGACY_RULE))):
            with self.subTest(label):
                # An ON that replaced it stopped between its add and its delete: both are ours, and
                # ours goes first, by the selector that names its device; that one last.
                self.reset()
                self.replace_rule('-4', 18402, *map(dict, order))
                self.kernel.calls.clear()
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertFalse([r for r in self.kernel.rules4 if r['priority'] == 18402])
                deletes = [call for call in self.kernel.calls if call[:5] == ('ip','-4','rule','del','pref')]
                self.assertEqual(deletes[-2:], [('ip','-4','rule','del','pref','18402','iif','lo','lookup','20260'),
                                                ('ip','-4','rule','del','pref','18402','lookup','20260')])

    def test_a_failed_delete_is_reported_and_a_repeated_off_finishes(self):
        error = 'RTNETLINK answers: Operation not permitted'
        for kind, attribute, said, residue in (
                # Every delete fails: all eleven IPv4 rules stay, and the IPv6 ones are not tried.
                ('rule', 'rule_delete_error', '本功能的 -4 策略路由删除失败；guard 保留：',
                 '检查异常：OFF 状态仍有 11 条 -4 策略路由残留\n检查异常：OFF 状态仍有路由表 20260 的 1 条 -4 路由残留\n'
                 '检查异常：OFF 状态仍有 6 条 -6 策略路由残留\n'),
                ('route', 'route_delete_error', '路由表 20260 中本功能的 -4 路由删除失败；guard 保留：',
                 '检查异常：OFF 状态仍有路由表 20260 的 1 条 -4 路由残留')):
            with self.subTest(kind):
                self.reset()
                setattr(self.kernel, attribute, (2, error))
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('off')
                self.assertEqual(str(caught.exception), said + error)
                # Still the shutdown-stage guard: nothing goes out direct while the route stays.
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                self.assertEqual(self.load_state()['phase'], 'disabling')
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('OFF，但存在残留配置', output)
                self.assertIn(residue, output)
                setattr(self.kernel, attribute, None)
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertFalse(self.kernel.guard)
                self.assertEqual((self.kernel.routes4, self.kernel.routes6), ([], []))

    def test_route_cleanup_where_the_table_never_existed_changes_nothing(self):
        self.make_off()
        self.kernel.calls.clear()
        for _ in range(2):
            self.g['remove_routes'](self.load_state())
        self.assertEqual(self.mutations(), [])
        # Only listings: of the rules, and a dump of all tables instead of asking for a missing one.
        self.assertEqual(set(self.kernel.calls), {('ip','-N','-j','-4','rule','show'), ('ip','-N','-j','-6','rule','show'),
                                                  ('ip','-N','-j','-4','route','show','table','all'),
                                                  ('ip','-N','-j','-6','route','show','table','all')})

    def test_off_recognises_its_rules_by_shape_when_the_state_file_is_lost(self):
        self.statefile.unlink()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual((self.kernel.rules4, self.kernel.rules6),
                         ([LOCAL_RULE, MAIN_RULE, DEFAULT_RULE], [LOCAL_RULE, MAIN_RULE]))
        self.assertEqual((self.kernel.routes4, self.kernel.routes6), ([], []))

    def test_off_status_reports_leftover_routes_and_dns_mappings(self):
        cases = (('blackhole', lambda: self.kernel.routes4.append(dict(BLACKHOLE_ROUTE)),
                  '检查异常：OFF 状态仍有路由表 20260 的 1 条 -4 路由残留'),
                 ('IPv6 unreachable', lambda: self.kernel.routes6.append(dict(UNREACHABLE_ROUTE)),
                  '检查异常：OFF 状态仍有路由表 20260 的 1 条 -6 路由残留'),
                 ('DNS mappings', lambda: self.kernel.zone_entries.extend([ZONE_ENTRY.format(mark=DNS_MARK)] * 2),
                  '检查异常：OFF 状态仍有 2 条本功能 DNS 映射'))
        for label, leave, said in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                leave()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('代理状态：OFF，但存在残留配置', output)
                self.assertIn(said, output)
                self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
                # That suggestion holds: OFF removes it, and then nothing is left.
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertNotIn('检查异常', output)
        with self.subTest('mappings that cannot be listed are reported, not taken for none'):
            self.reset()
            self.make_off()
            self.kernel.zone_list_error = 'conntrack v1.4.8 (conntrack-tools): Operation not permitted'
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：无法列出本功能 DNS conntrack 映射：conntrack v1.4.8 (conntrack-tools): '
                          'Operation not permitted', output)
        with self.subTest("someone else's route in table 20260 is no residue"):
            self.reset()
            self.make_off()
            self.kernel.routes4.append({'dst': 'default', 'dev': 'eth9', 'flags': []})
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)

    # Resolver baseline: only a real migration of the legacy TUN resolver depends on it.

    def obsolete_cases(self):
        return (('WSL no longer generates its resolver', None, None),
                ('both written by the old controller', self.file_snapshot(self.managed), self.managed),
                ('malformed baseline, WSL file without nameserver', {'kind': 'lost'}, b'# no DNS servers\n'))

    def unrecoverable_legacy_resolver(self):
        """resolv.conf still is the old TUN resolver and nothing verifiable can replace it."""
        self.set_resolver(self.managed)
        self.patch_state(resolver_before=self.file_snapshot(self.managed))
        self.wsl.write_bytes(self.managed)

    def test_off_and_boot_off_ignore_obsolete_baseline_of_unmanaged_resolver(self):
        for label, baseline, fallback in self.obsolete_cases():
            for from_boot in (False, True):
                with self.subTest(label, boot=from_boot):
                    self.reset()
                    self.obsolete_baseline(baseline, fallback)
                    before = self.resolver_identity()
                    result, output = self.capture('off', from_boot=from_boot)
                    self.assertEqual(result, 0, output)
                    self.assertIn('代理状态：已关闭（恢复原网络）', output)
                    # The resolver in use was not ours to restore and is left alone.
                    self.assertEqual(self.resolver_identity(), before)
                    self.assertFalse(self.kernel.guard)
                    self.assertFalse(self.kernel.core)
                    self.assertFalse(self.enabled.exists())
                    self.assertEqual(self.load_state()['phase'], 'off')

    def test_boot_off_after_terminated_on_session_ignores_obsolete_baseline(self):
        # wsl --terminate while ON: flag and state persist, kernel state is gone.
        self.obsolete_baseline()
        self.kernel.clear()
        before = self.resolver_identity()
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), before)
        self.assertFalse(self.enabled.exists())
        self.assertEqual(self.load_state()['phase'], 'off')
        # Nothing was left in the kernel to take away: the event says so.
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed'
                                           ' (0 rules, 0 routes, guard table absent, core not running); '
                                           + CONTROLLER_ID))

    def test_repeated_on_ignores_obsolete_baseline_of_unmanaged_resolver(self):
        for label, baseline, fallback in self.obsolete_cases():
            with self.subTest(label):
                self.reset()
                self.obsolete_baseline(baseline, fallback)
                before = self.resolver_identity()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertNotIn('检查异常', output)
                self.assertEqual(self.resolver_identity(), before)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)
                # The dead baseline is replaced by the resolver actually in use.
                saved = self.load_state()['resolver_before']
                self.assertEqual(saved, self.g['resolver_snapshot']())
                self.assertTrue(self.g['safe_snapshot'](saved))

    def test_repeated_on_repairs_baseline_from_verified_wsl_file_as_before(self):
        # Unchanged order of preference: a usable saved baseline, else WSL's verified file.
        self.set_resolver(b'# regenerated as a regular file\nnameserver 10.255.255.254\n')
        self.patch_state(resolver_before={'kind': 'lost'})
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.load_state()['resolver_before'], self.good)
        self.assertFalse(self.resolv.is_symlink())

    def test_repeated_on_leaves_baseline_alone_when_nothing_usable_exists(self):
        # No baseline, no WSL file and a resolver that links to nothing: glibc asks its
        # default, which is taken over, and the ON itself is not held hostage by the baseline.
        self.patch_state(resolver_before={'kind': 'lost'})
        self.resolv.unlink()
        self.resolv.symlink_to(self.root/'wsl'/'missing.conf')
        self.wsl.unlink()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual([line for line in output.splitlines() if line.startswith(('检查异常：', '提示：'))],
                         ['提示：' + GLIBC_DEFAULT_NOTE.format(self.resolv)])
        self.assertTrue(self.kernel.guard)
        self.assertTrue(self.enabled.exists())
        self.assertEqual(self.load_state()['resolver_before'], {'kind': 'lost'})

    def test_first_on_ignores_obsolete_baseline_of_unmanaged_resolver(self):
        for label, baseline, fallback in self.obsolete_cases():
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.obsolete_baseline(baseline, fallback)
                before = self.resolver_identity()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.resolver_identity(), before)
                self.assertEqual(self.load_state()['resolver_before'], self.g['resolver_snapshot']())

    def test_legacy_resolver_without_safe_baseline_is_never_replaced(self):
        with self.subTest('repeated ON keeps the guard it re-applied first'):
            self.unrecoverable_legacy_resolver()
            with self.assertRaisesRegex(RuntimeError, re.escape(BAD_BASELINE)):
                self.capture('on')
            self.assertEqual(self.resolv.read_bytes(), self.managed)
            self.assertEqual(self.mutations(), [('nft','-f','-')])
            self.assertIn('dns_nat_output', chains(self.kernel.table))
            self.assertTrue(self.enabled.exists())
            self.assertTrue(self.kernel.core)
            self.assertEqual(self.kernel.handshakes, [])
        for from_boot in (False, True):
            with self.subTest('OFF refuses before any change', boot=from_boot):
                self.reset()
                self.unrecoverable_legacy_resolver()
                before = self.world()
                with self.assertRaisesRegex(RuntimeError, re.escape(BAD_BASELINE)):
                    self.capture('off', from_boot=from_boot)
                self.assertEqual(self.world(), before)
                self.assertEqual(self.mutations(), [])
                self.assertEqual(self.syslog.records, [])

    def test_legacy_resolver_migrates_through_verified_wsl_fallback(self):
        # The saved baseline is unusable, but WSL's own file can be verified: migration still works.
        for label, action, arguments in (('repeated ON', 'on', {}), ('OFF', 'off', {}),
                                         ('boot-off', 'off', {'from_boot': True})):
            with self.subTest(label):
                self.reset()
                self.set_resolver(self.managed)
                self.patch_state(resolver_before=self.file_snapshot(self.managed))
                result, output = self.capture(action, **arguments)
                self.assertEqual(result, 0, output)
                self.assertEqual(os.readlink(self.resolv), str(self.wsl))
                self.assertEqual(self.load_state()['resolver_before'], self.good)
                self.assertEqual(self.enabled.exists(), action == 'on')

    # status.

    def test_healthy_status_returns_zero_without_mutation(self):
        before = (self.resolver_identity(), self.statefile.read_bytes())
        result, output = self.capture('status')
        self.assertEqual(result,0,output)
        self.assertIn('代理状态：已开启（公网经代理；私网直连）',output)
        self.assertIn(DNS_TAKEOVER,output)
        self.assertIn(CHECK_OK,output)
        self.assertIn('默认 DNS 连通性：'+PROBE_OK[1],output)
        self.assertNotIn('检查异常',output)
        self.assertEqual(self.probes,[4])
        self.assertFalse(any('stop' in call or 'restart' in call or 'delete' in call or '-D' in call
                             for call in self.kernel.calls))
        self.assertEqual(self.kernel.loads,[])
        self.assertEqual((self.resolver_identity(), self.statefile.read_bytes()),before)
        self.assertEqual(self.syslog.records,[])

    def test_status_reports_baseline_only_with_legacy_resolver(self):
        def issues(output):
            return [line for line in output.splitlines() if line.startswith('检查异常：')]
        for label, baseline, fallback in self.obsolete_cases():
            with self.subTest('ON, unmanaged resolver', baseline=label):
                self.reset()
                self.obsolete_baseline(baseline, fallback)
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)
                self.assertEqual(issues(output), [])
                self.assertIn(CHECK_OK, output)
                self.assertEqual(self.probes, [4])
        legacy = '检查异常：仍残留旧版 TUN resolver；需要迁移回原 DNS'
        for label, baseline, expected in (('unusable', self.file_snapshot(self.managed), [legacy, '检查异常：原 DNS 恢复备份不可用']),
                                          ('usable', self.good, [legacy])):
            with self.subTest('ON, legacy resolver', baseline=label):
                self.reset()
                self.set_resolver(self.managed)
                self.patch_state(resolver_before=baseline)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('代理状态：ON，但配置异常', output)
                self.assertEqual(issues(output), expected)
                self.assertIn(NOT_PROBED, output)
        with self.subTest('OFF, unmanaged resolver, obsolete baseline'):
            self.reset()
            self.make_off()
            self.obsolete_baseline()
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            self.assertEqual(issues(output), [])

    def test_flushed_ruleset_is_reported_and_repeated_on_restores_guard_first(self):
        # "nft flush ruleset" (or nftables.service loading a file that flushes) removed inet xq_proxy while ON.
        self.kernel.guard, self.kernel.table = False, ''
        result, output = self.capture('status')
        self.assertEqual(result, 1)
        self.assertIn('代理状态：ON，但配置异常', output)
        self.assertIn('防直连：缺失', output)
        self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                         ['检查异常：防直连规则表缺失'])
        self.assertIn('建议执行：xq_proxyon 重新应用配置，或 xq_proxyoff 恢复普通网络', output)
        self.assertIn(NOT_PROBED, output)
        # status only reports; the table stays missing until ON or OFF is run.
        self.assertEqual(self.mutations(), [])
        self.assertFalse(self.kernel.guard)
        self.kernel.calls.clear()
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        # Re-loading the guard is all ON changes. Its first change is the block-only guard,
        # before the checks that may refuse, the gateway lookup and Karing; then the full one.
        calls = self.kernel.calls
        self.assertEqual(self.mutations(), [('nft','-f','-')] * 3)
        self.assertEqual(self.kernel.loads[0], self.g['guard_text'](self.state, dns_active=False))
        first = calls.index(('nft','-f','-'))
        for later in (('nft','-j','list','ruleset'), SS_ENTRY,
                      ('ip','-j','-4','route','show','table','main','default')):
            self.assertLess(first, calls.index(later))
        self.assertLess(first, self.handshake_index())
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertEqual(self.load_state()['guard_digest'], sha256(self.kernel.table))
        # The running core is kept, and this ON is complete again.
        self.assertEqual(self.kernel.main_pid, pid)
        self.assertEqual(self.load_state()['phase'], 'active')
        self.assertIn((syslog.LOG_WARNING, 'guard missing while ON: block-only guard loaded before the checks'),
                      self.syslog.records)

    def test_wsl_rewritten_resolver_is_not_flagged(self):
        # WSL may regenerate or relink resolv.conf while ON (the 2026-11-14 outage).
        # Interception is in nft, so none of these is a configuration issue.
        other = self.root/'wsl'/'other.conf'
        other.write_text('nameserver 172.21.32.1\n')
        def relink():
            self.resolv.unlink()
            self.resolv.symlink_to(other)
        cases = (('formerly "wrong DNS" fixture', lambda: self.set_resolver(b'nameserver 172.30.255.20\n')),
                 ('regenerated as a regular file', lambda: self.set_resolver(self.wsl.read_bytes())),
                 ('relinked elsewhere', relink),
                 ('IPv6 entry beside IPv4', lambda: self.set_resolver(b'nameserver fd00::53\nnameserver 9.9.9.9\n')))
        for label, change in cases:
            with self.subTest(label):
                change()
                self.probes.clear()
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)
                self.assertNotIn('检查异常', output)
                self.assertIn(CHECK_OK, output)
                self.assertEqual(self.probes, [4])

    def test_resolver_without_usable_ipv4_dns_returns_nonzero(self):
        cases = ((b'nameserver fd00::53\n', '默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）'),
                 (b'nameserver fd00::1\nnameserver fd00::2\nnameserver ::1\nnameserver 9.9.9.9\n', FOURTH_ONLY))
        for data, issue in cases:
            with self.subTest(data=data):
                self.set_resolver(data)
                result, output = self.capture('status')
                self.assertEqual(result,1)
                self.assertIn('ON，但配置异常',output)
                self.assertIn('检查异常：'+issue,output)
                self.assertIn(NOT_PROBED,output)
                self.assertEqual(self.probes,[])

    def test_resolver_is_read_as_glibc_reads_it(self):
        # (resolv.conf, the servers glibc asks, those it never asks, rotate), as glibc 2.39 reads it.
        default = ['127.0.0.1']
        cases = (
            (b'nameserver 9.9.9.9\n', ['9.9.9.9'], [], False),
            (b'nameserver\t9.9.9.9\t# the resolver\n', ['9.9.9.9'], [], False),
            (b'nameserver 9.9.9.9 1.1.1.1\n', ['9.9.9.9'], [], False),             # the first word alone
            (b' nameserver 9.9.9.9\n\tnameserver 1.1.1.1\n', default, [], False),  # not at the start
            (b'#nameserver 1.1.1.1\n;nameserver 1.0.0.1\n', default, [], False),
            (b'NAMESERVER 9.9.9.9\nnameservers 1.1.1.1\nnameserver\n', default, [], False),
            (b'nameserver 9.9.9.9\r\n', default, [], False),                       # CRLF: the CR spoils it
            (b'nameserver 9.9.9.9#x\nnameserver 300.1.1.1\nnameserver not-an-ip\n', default, [], False),
            (b'nameserver 9.9.9.9\x00 junk\nname\x00server 1.1.1.1\n', ['9.9.9.9'], [], False),  # NUL ends a line
            (b'nameserver 9.9.9.9\xff\n', default, [], False),
            (b'nameserver 127.1\nnameserver 0x7f.0.0.2\n', ['127.0.0.1', '127.0.0.2'], [], False),
            (b'nameserver fe80::1%eth0\nnameserver ::ffff:9.9.9.9\n', ['fe80::1%eth0', '::ffff:9.9.9.9'], [], False),
            (b'nameserver 1.1.1.1\nnameserver 1.0.0.1\nnameserver 8.8.8.8\nnameserver 9.9.9.9\n',
             ['1.1.1.1', '1.0.0.1', '8.8.8.8'], ['9.9.9.9'], False),
            (b'options timeout:1 rotate\nnameserver 9.9.9.9\n', ['9.9.9.9'], [], True),
            (b'options\trotatex\n', default, [], True),                              # options by their prefix
            (b'# options rotate\noptions edns0\n', default, [], False),
            (b'', default, [], False),
        )
        for data, used, unused, rotate in cases:
            with self.subTest(data=data):
                asked, never, rotates = self.g['glibc_servers'](data)
                self.assertEqual(([self.g['shown'](entry) for entry in asked], [self.g['shown'](entry) for entry in never],
                                  rotates), (used, unused, rotate))
        # Under ON every IPv4 server, an IPv4-mapped one and glibc's default included, is taken over.
        taken_over = self.g['taken_over']
        self.assertEqual([str(taken_over(address)) for address, _ in self.g['glibc_servers'](
            b'nameserver ::ffff:9.9.9.9\nnameserver fd00::53\n')[0]], ['9.9.9.9', 'None'])

    def test_resolver_issues_and_notes_follow_glibc(self):
        self.patch_state(phase='active')
        before = '被阻断的 {} 排在 IPv4 nameserver 之前：glibc 每次解析先在它上面失败一次，再问下一个'
        cases = (
            (b'nameserver 10.255.255.254\n', [], []),
            (b'nameserver 9.9.9.9\nnameserver fd00::53\n', [], []),     # asked only when the first fails
            (b'nameserver fd00::53\nnameserver fe80::1%eth0\nnameserver 9.9.9.9\n', [],
             [before.format('fd00::53、fe80::1%eth0')]),
            (b'options rotate\nnameserver 9.9.9.9\nnameserver fd00::53\n', [],
             [f'{self.resolv} 启用了 rotate：被阻断的 fd00::53 会轮流排在首位，这些解析先在它上面失败一次，再问下一个']),
            (b'nameserver 9.9.9.9\nnameserver 1.1.1.1\nnameserver 8.8.8.8\nnameserver 1.0.0.1\nnameserver ::1\n', [],
             ['glibc 只使用前 3 个 nameserver，不会查询 1.0.0.1、::1']),
            (b'search example.test\n', [], [GLIBC_DEFAULT_NOTE.format(self.resolv)]),
            (b'nameserver fd00::53\n', ['默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）'], []),
            (b'nameserver fd00::1\nnameserver fd00::2\nnameserver fd00::3\nnameserver 9.9.9.9\n', [FOURTH_ONLY], []),
        )
        for data, issues, notes in cases:
            with self.subTest(data=data):
                self.set_resolver(data)
                self.assertEqual((self.g['resolver_issues'](), self.g['resolver_notes']()), (issues, notes))
                result, output = self.capture('status')
                self.assertEqual(result, 1 if issues else 0, output)
                self.assertEqual([line for line in output.splitlines() if line.startswith('提示：')],
                                 ['提示：' + note for note in notes])
        # What glibc cannot open counts as empty: its default, which ON takes over.
        for label, change in (('no resolv.conf', lambda: self.resolv.unlink()),
                              ('a directory', lambda: (self.resolv.unlink(), self.resolv.mkdir())),
                              ('a link to nothing', lambda: (self.resolv.unlink(),
                                                             self.resolv.symlink_to(self.root/'missing.conf')))):
            with self.subTest(label):
                self.reset()
                change()
                self.assertEqual((self.g['resolver_issues'](), self.g['resolver_notes']()),
                                 ([], [GLIBC_DEFAULT_NOTE.format(self.resolv)]))
        # Any other read error is one.
        def unreadable():
            raise OSError(errno.EIO, 'Input/output error')
        self.g['RESOLV'] = SimpleNamespace(read_bytes=unreadable)
        self.assertEqual((self.g['resolver_issues'](), self.g['resolver_notes']()), (['DNS 配置不可读取'], []))

    def test_first_on_takes_over_glibcs_default_resolver(self):
        # No nameserver glibc accepts (or no resolv.conf): glibc asks 127.0.0.1, translated like any other.
        for label, change in (('no nameserver', lambda: self.set_resolver(b'# no DNS servers\nsearch example.test\n')),
                              ('unparsable nameserver', lambda: self.set_resolver(b'nameserver not-an-ip\n')),
                              ('CRLF file', lambda: self.set_resolver(b'nameserver 9.9.9.9\r\n')),
                              ('no resolv.conf', lambda: self.resolv.unlink())):
            with self.subTest(label):
                self.reset()
                self.make_off()
                change()
                before = self.resolver_identity()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn('提示：' + GLIBC_DEFAULT_NOTE.format(self.resolv), output)
                self.assertEqual(self.resolver_identity(), before)
        result, network = self.real_probe(b'search example.test\n', {'127.0.0.1': dns_answer()})
        self.assertEqual(result, (True, '成功（默认 DNS 127.0.0.1，example.com A）'))
        self.assertEqual([server for server, _ in network.sent], [('127.0.0.1', 53)])

    def test_legacy_tun_resolver_status_returns_nonzero(self):
        for data in (b'nameserver 172.30.255.2\nnameserver 9.9.9.9\n', self.managed,
                     (self.g['DNS_HEADER']+'\nnameserver 9.9.9.9\n').encode()):
            with self.subTest(data=data):
                self.set_resolver(data)
                result, output = self.capture('status')
                self.assertEqual(result,1)
                self.assertIn('检查异常：仍残留旧版 TUN resolver；需要迁移回原 DNS',output)

    def test_dns_takeover_drift_is_reported(self):
        def edit_guard():
            self.kernel.table += '# edited by hand\n'
        cases = (
            ('guard edited by hand', edit_guard, 'DNS 接管或防直连规则与已安装摘要不匹配'),
            # The block-only form on record while ON: an ON that put it back has not completed.
            ('guard left in OFF shutdown shape', lambda: self.record_blocking_guard(phase='active'),
             PENDING + BLOCKING + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'),
            ('UDP listener missing', lambda: self.kernel.listening.update({'-u': False}), '本地 DNS TCP/UDP 40 监听不完整'),
            ('TCP listener missing', lambda: self.kernel.listening.update({'-t': False}), '本地 DNS TCP/UDP 40 监听不完整'),
            ('listener not on loopback', lambda: setattr(self.kernel, 'dns_bind', '0.0.0.0:40'),
             '本地 DNS TCP/UDP 40 监听不完整'),
            ('conntrack removed', lambda: self.conntrack.unlink(), '缺少 conntrack，无法安全关闭 DNS 接管'),
            ('core config drifted', lambda: self.config.write_text('{}\n'), '代理核心配置偏离预期'),
            # 2026-12-09 (revision D, item 23): json.loads alone takes the last "route" for the whole.
            ('a repeated key', lambda: self.config.write_text(json.dumps(self.g['config'](self.state), indent=2).replace(
                '\n  "route": ', '\n  "route": {"auto_detect_interface": true},\n  "route": ', 1)),
             "代理核心配置偏离预期（对象中有重复的键 'route'）"),
            ('core not reloaded', lambda: self.write_record(config_digest='0'*64), '当前核心尚未加载最新配置'),
            ('core binary replaced', lambda: self.core_binary.write_bytes(b'other\n'), '代理核心二进制已变化，需要重启加载'),
            ('core config missing', lambda: self.config.unlink(), '代理核心配置或二进制不可检查'),
            # The record of the core's start: of another start, never confirmed, gone, or not root's alone.
            ('core started without prepare', lambda: self.record.unlink(), NO_RECORD),
            ('record of an earlier start', lambda: self.write_record(invocation=invocation(0)), NO_RECORD),
            ('start not confirmed', lambda: self.write_record(loaded=False), UNCONFIRMED),
            ('record open to others', lambda: self.record.chmod(0o644),
             f'核心启动记录 {self.record} 不是 root 专用的普通文件（应为 root 所有、权限 0600）'),
            ('record unreadable', lambda: self.record.write_text('not json\n'),
             f'核心启动记录 {self.record} 无法读取（不是 JSON 对象）'),
        )
        for label, change, issue in cases:
            with self.subTest(label):
                self.reset()
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('代理状态：ON，但配置异常', output)
                self.assertIn('配置检查：异常', output)
                self.assertIn('检查异常：' + issue, output)
                self.assertIn('建议执行：xq_proxyon 重新应用配置，或 xq_proxyoff 恢复普通网络', output)
                self.assertIn(NOT_PROBED, output)
                self.assertEqual(self.probes, [])

    def test_failed_default_dns_probe_returns_nonzero(self):
        def broken(timeout=4):
            raise OSError('[Errno 2] No such file or directory')
        timed_out = (False, '10.255.255.254: timed out')
        # One record, with what the upstream probe past the core found (2026-12-10, revision E, item 18): its
        # answer and the default DNS probed again; none where the default probe sent no query to compare with.
        for label, setup, detail, upstream in (
                ('probe timed out', lambda: setattr(self, 'probe_result', timed_out), '10.255.255.254: timed out',
                 UPSTREAM_OK[len(UPSTREAM):] + TOOK + '；默认 DNS 复测：10.255.255.254: timed out'),
                ('resolver vanished during the probe', lambda: self.g.update(dns_probe=broken),
                 '[Errno 2] No such file or directory', NOT_COMPARED[len(UPSTREAM):])):
            with self.subTest(label):
                self.reset()
                setup()
                self.g['time'] = Clock()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                # The configuration itself is complete; only the default DNS path failed.
                self.assertIn('代理状态：已开启（公网经代理；私网直连）', output)
                self.assertIn(CHECK_OK, output)
                self.assertIn('默认 DNS 连通性：' + detail, output)
                self.assertIn('配置完整，但默认 DNS 探测失败；请检查上游和服务日志。', output)
                self.assertNotIn('建议执行', output)
                self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: ' + detail
                                                        + '; upstream DoH probe as xq-proxy: ' + upstream)])
                self.assertEqual(len(self.kernel.handshakes), 1 if upstream.startswith('成功') else 0)

    def test_wrong_rule_uid_and_table_return_nonzero(self):
        cases = (('-4', 18400, 'iif', 'eth0', 'TUN 返回路由规则'),
                 ('-4', 18401, 'uid_start', 1000, '代理用户路由规则'),
                 ('-4', 18401, 'uid_end', 1000, '代理用户路由规则'),
                 ('-4', 18402, 'table', '254', 'IPv4 TUN 路由规则'),
                 ('-4', 18402, 'iif', 'eth0', 'IPv4 TUN 路由规则'),
                 ('-6', 18402, 'iif', 'xq-tun', 'IPv6 阻断路由规则'),
                 ('-4', 18388, 'ipproto', 'ipproto-6', 'IPv4 UDP DNS 路由规则'),
                 ('-4', 18389, 'dport', 853, 'IPv4 TCP DNS 路由规则'),
                 ('-4', 18388, 'table', '254', 'IPv4 UDP DNS 路由规则'),
                 ('-4', 18389, 'iif', 'eth0', 'IPv4 TCP DNS 路由规则'),
                 ('-6', 18388, 'action', '6', 'IPv6 UDP DNS 阻断规则'),
                 ('-6', 18389, 'ipproto', 'ipproto-17', 'IPv6 TCP DNS 阻断规则'),
                 ('-4', 18390, 'dstlen', 16, 'IPv4 私网直连路由规则（10.0.0.0/8）'),
                 ('-4', 18395, 'dst', '255.255.255.0', 'IPv4 私网直连路由规则（255.255.255.255/32）'),
                 ('-4', 18393, 'table', '20260', 'IPv4 私网直连路由规则（169.254.0.0/16）'),
                 ('-6', 18391, 'iif', 'eth0', 'IPv6 私网直连路由规则（fe80::/10）'),
                 ('-6', 18392, 'dst', 'ff02::', 'IPv6 私网直连路由规则（ff00::/8）'))
        for family, priority, key, value, label in cases:
            with self.subTest(family=family, priority=priority, key=key):
                self.reset()
                rule = next(rule for rule in (self.kernel.rules4 if family == '-4' else self.kernel.rules6)
                            if rule['priority'] == priority)
                rule[key] = value
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + label + '缺失或不匹配', output)
                self.assertEqual(output.count('缺失或不匹配'), 1, output)
        with self.subTest('the rule before 2026-11-28 at 18402'):
            # Ours to replace (xq_proxyon), but not the one this version wants.
            self.reset()
            self.replace_rule('-4', 18402, dict(LEGACY_RULE))
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：IPv4 TUN 路由规则缺失或不匹配', output)

    def test_wrong_ipv4_default_route_status_returns_nonzero(self):
        self.kernel.routes4 = [{'dst':'default','dev':'eth0'}]
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('IPv4 默认路由',output)

    def test_extra_rule_selectors_are_not_reported_complete(self):
        # As ip -N -j shows a selector more: a source or destination prefix, a mark, a transport, a port.
        cases = (('-4', 18402, {'src': '192.0.2.0', 'srclen': 24}, 'IPv4 TUN 路由规则'),
                 ('-4', 18402, {'dst': '198.51.100.0', 'dstlen': 24}, 'IPv4 TUN 路由规则'),
                 ('-4', 18402, {'fwmark': '0x1'}, 'IPv4 TUN 路由规则'),
                 ('-4', 18402, {'ipproto': 'ipproto-6'}, 'IPv4 TUN 路由规则'),
                 ('-6', 18402, {'dport': 53}, 'IPv6 阻断路由规则'),
                 ('-4', 18400, {'fwmark': '0x1'}, 'TUN 返回路由规则'),
                 ('-4', 18388, {'dst': '10.0.0.0', 'dstlen': 8}, 'IPv4 UDP DNS 路由规则'),
                 ('-6', 18389, {'uid_start': 0, 'uid_end': 0}, 'IPv6 TCP DNS 阻断规则'),
                 ('-4', 18390, {'fwmark': '0x1'}, 'IPv4 私网直连路由规则（10.0.0.0/8）'),
                 ('-4', 18394, {'ipproto': 'ipproto-17'}, 'IPv4 私网直连路由规则（224.0.0.0/4）'),
                 ('-6', 18390, {'src': 'fd00::', 'srclen': 8}, 'IPv6 私网直连路由规则（fc00::/7）'))
        for family, priority, extra, label in cases:
            with self.subTest(family=family, priority=priority, extra=extra):
                self.reset()
                next(rule for rule in (self.kernel.rules4 if family == '-4' else self.kernel.rules6)
                     if rule['priority'] == priority).update(extra)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + label + '缺失或不匹配', output)

    def test_duplicate_policy_rule_is_not_reported_complete(self):
        for family, rule, label in (('-4', RULES4[11], 'IPv4 TUN 路由规则'), ('-4', RULES4[1], 'IPv4 UDP DNS 路由规则'),
                                    ('-6', RULES6[4], 'IPv6 私网直连路由规则（fe80::/10）')):
            with self.subTest(label):
                self.reset()
                self.add_rules(family, rule)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + label + '缺失或不匹配', output)

    def test_changed_gateway_status_returns_nonzero(self):
        self.g['gateway'] = lambda: ('172.22.32.1','eth0')
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('代理上游与当前 Windows 网关或网卡不一致',output)

    def test_unavailable_gateway_status_returns_nonzero(self):
        def unavailable():
            raise RuntimeError('no gateway')
        self.g['gateway'] = unavailable
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('物理默认网关不可用',output)

    def test_missing_ipv6_unreachable_status_returns_nonzero(self):
        self.kernel.routes6 = [{'dst':'default','dev':'eth0','type':'unicast'}]
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('IPv6 不可达路由',output)

    def test_off_with_dns_residue_is_not_reported_clean(self):
        self.make_off()
        self.set_resolver(self.managed)
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('OFF，但存在残留配置',output)
        self.assertIn('检查异常：OFF 状态仍有代理核心、防火墙或 TUN DNS 残留',output)
        self.assertNotIn('DNS 接管',output)
        self.assertEqual(self.probes,[])

    # Default DNS probe (status), against a fake resolver network.

    def test_dns_probe_accepts_matching_answer(self):
        result, network = self.real_probe(b'nameserver 10.255.255.254\n', {'10.255.255.254': dns_answer()})
        self.assertEqual(result, PROBE_OK)
        (server, query), = network.sent
        self.assertEqual(server, ('10.255.255.254', 53))
        # One recursive A query for example.com.
        self.assertEqual(query[2:], struct.pack('!HHHHH', 0x0100, 1, 0, 0, 0)
                         + b'\x07example\x03com\x00\x00\x01\x00\x01')
        self.assertTrue(0 < network.timeouts[0] <= 4)

    def test_dns_probe_rejects_unusable_answers(self):
        cases = {
            'other query ID': (dns_answer(same_id=False), 'DNS 响应 ID/长度不匹配'),
            'short header': (lambda query: query[:2] + b'\x81\x80', 'DNS 响应 ID/长度不匹配'),
            'not a response': (dns_answer(flags=0x0100), 'DNS 响应未返回成功答案'),
            'NXDOMAIN': (dns_answer(flags=0x8183), 'DNS 响应未返回成功答案'),
            'truncated': (dns_answer(flags=0x8380), 'DNS 响应未返回成功答案'),
            'no answer record': (dns_answer(answers=0), 'DNS 响应未返回成功答案'),
            'two questions': (dns_answer(questions=2), 'DNS 响应未返回成功答案'),
            'timeout': (TimeoutError('timed out'), 'timed out'),
            'refused': (ConnectionRefusedError(111, 'Connection refused'), '[Errno 111] Connection refused'),
        }
        for label, (answer, detail) in cases.items():
            with self.subTest(label):
                result, _ = self.real_probe(b'nameserver 10.255.255.254\n', {'10.255.255.254': answer})
                self.assertEqual(result, (False, '10.255.255.254: ' + detail))

    def test_dns_probe_tries_next_ipv4_server_within_budget(self):
        result, network = self.real_probe(b'nameserver fd00::53\nnameserver 10.255.255.254\nnameserver 9.9.9.9\n',
                                          {'10.255.255.254': TimeoutError('timed out'), '9.9.9.9': dns_answer()})
        self.assertEqual(result, (True, '成功（默认 DNS 9.9.9.9，example.com A）'))
        self.assertEqual([server for server, _ in network.sent], [('10.255.255.254', 53), ('9.9.9.9', 53)])
        # The first server gets its share of the 4 s budget, never all of it.
        self.assertTrue(0 < network.timeouts[0] <= 2)
        self.assertTrue(all(0 < value <= 4 for value in network.timeouts))
        result, _ = self.real_probe(b'nameserver 10.255.255.254\nnameserver 9.9.9.9\n',
                                    {'10.255.255.254': TimeoutError('timed out'), '9.9.9.9': dns_answer(flags=0x8182)})
        self.assertEqual(result, (False, '10.255.255.254: timed out; 9.9.9.9: DNS 响应未返回成功答案'))

    def test_dns_probe_sends_nothing_without_ipv4_server_or_time(self):
        result, network = self.real_probe(b'nameserver fd00::53\n', {})
        self.assertEqual(result, (False, '默认 resolver 没有 IPv4 DNS（IPv6 仍按策略阻断）'))
        self.assertEqual(network.sent, [])
        result, network = self.real_probe(b'nameserver 10.255.255.254\n', {'10.255.255.254': dns_answer()}, timeout=0)
        self.assertEqual(result, (False, '默认 DNS 探测超时'))
        self.assertEqual(network.sent, [])

    # Invocation: absolute paths, no inherited directory or environment, isolated interpreters.

    def test_every_command_is_given_by_its_absolute_path(self):
        # The fake kernel refuses a bare name; here, the whole set a cycle uses.
        self.make_off()
        self.kernel.argv.clear()
        for action in ('on', 'status', 'off', 'status'):
            self.capture(action)
        self.capture('off', from_boot=True)
        self.assertEqual({argv[0] for argv in self.kernel.argv},
                         set(TOOLS) | {str(self.conntrack), str(self.core_binary)})
        # conntrack and sing-box are the test's stand-ins here; the controller's own paths:
        fresh = runpy.run_path(str(CONTROLLER), run_name='offline_controller_paths')
        self.assertEqual({name: fresh[name] for name in ('IP', 'NFT', 'SS', 'SYSTEMCTL', 'RUNUSER', 'PYTHON',
                                                          'CONNTRACK', 'CORE')},
                         {'IP': '/usr/sbin/ip', 'NFT': '/usr/sbin/nft', 'SS': '/usr/bin/ss',
                          'SYSTEMCTL': '/usr/bin/systemctl', 'RUNUSER': '/usr/sbin/runuser',
                          'PYTHON': '/usr/bin/python3', 'CONNTRACK': '/usr/sbin/conntrack',
                          'CORE': Path('/usr/bin/sing-box')})

    def test_commands_get_neither_the_callers_directory_nor_its_environment(self):
        calls = []
        def record(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        self.g['subprocess'] = SimpleNamespace(run=record)
        self.original['run'](['/usr/bin/true'])
        self.assertEqual(calls, [(['/usr/bin/true'], {
            'input': None, 'text': True, 'capture_output': True, 'timeout': 35, 'cwd': '/',
            'env': {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}, 'close_fds': True})])
        # Really run: a socket.py where the caller stands, and on its PYTHONPATH, is not what
        # an interpreter the controller starts imports, and none of its environment arrives.
        planted = self.root/'caller'
        planted.mkdir()
        (planted/'socket.py').write_text('raise SystemExit(42)\n')
        self.g['subprocess'] = subprocess
        with contextlib.chdir(planted), mock.patch.dict(os.environ, {'PYTHONPATH': str(planted), 'LC_ALL': 'C'}):
            result = self.original['run'](['/usr/bin/python3', '-c', 'import os, socket\n'
                                           'print(os.getcwd()); print(socket.__file__); print(sorted(os.environ))'])
        self.assertEqual(result.stdout.splitlines()[0::2], ['/', "['LANG', 'PATH']"])
        self.assertNotIn(str(planted), result.stdout)

    def test_the_karing_probe_imports_nothing_from_where_it_was_started(self):
        self.g['preflight'](self.state)
        argv, = [argv for argv in self.kernel.argv if argv[0] == '/usr/sbin/runuser']
        self.assertEqual(argv[:7], ('/usr/sbin/runuser', '-u', 'xq-proxy', '--', '/usr/bin/python3', '-I', '-c'))
        # runuser keeps the directory it was started in; its interpreter, so started, here:
        planted = self.root/'somewhere'
        planted.mkdir()
        marker = self.root/'planted-module-ran'
        (planted/'socket.py').write_text(f'open({str(marker)!r}, "w").close()\nraise SystemExit(42)\n')
        env = {'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(planted)}
        source = 'import socket; print(socket.__file__)'
        result = subprocess.run([*argv[4:7], source], cwd=planted, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(str(planted), result.stdout)
        self.assertFalse(marker.exists())
        # The same without -I: the directory, and PYTHONPATH, come first, and the planted module runs.
        result = subprocess.run([argv[4], '-c', source], cwd=planted, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 42)
        self.assertTrue(marker.exists())

    def test_an_ordinary_account_gets_one_message_and_nothing_is_looked_at(self):
        def looked_at(*args, **kwargs):
            raise AssertionError('the controller looked at root\'s state')
        # Nor PID 1 and the network namespace: unreadable here, which would be refused in other words.
        self.g.update(os=Euid(1000), ENABLED=SimpleNamespace(exists=looked_at), load=looked_at,
                      STATEFILE=SimpleNamespace(exists=looked_at, read_text=looked_at),
                      NETNS=self.root/'no-such-namespace', PID1=self.root/'no-such-process')
        shutil.rmtree(self.lock_dir)        # as /run has it before any controller ran
        self.kernel.calls.clear()
        with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.invocation}):
            for action in ('on', 'off', 'status', 'boot-off', 'prepare', 'attach', 'nonsense'):
                with self.subTest(action):
                    code, out, err = self.run_entry(None, argv=['xq-proxyctl', action])
                    self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + NEED_ROOT + '\n'))
        self.assertEqual((self.syslog.records, self.kernel.calls), ([], []))
        self.assertFalse(os.path.lexists(self.lock_dir))

    def test_only_the_host_namespace_is_managed(self):
        def namespace():
            # unshare --net, ip netns exec: a network namespace of its own, the host's PID 1.
            other = self.host/'other-net'
            other.write_text('')
            (self.host/'self-net').unlink()
            (self.host/'self-net').symlink_to(other)
        def init():
            # unshare --pid --mount-proc: PID 1 is the namespace's own init.
            (self.host/'1'/'comm').write_text('bash\n')
        def unreadable():
            (self.host/'1'/'ns'/'net').unlink()
        cases = (('another network namespace', namespace,
                  '当前不在宿主（PID 1）的网络命名空间中：这里的规则和路由不是开关和记录所描述的；拒绝执行'),
                 ('PID 1 not systemd', init, 'PID 1 不是 systemd（看到的不是本发行版的系统）；拒绝执行'),
                 ('PID 1 unreadable', unreadable, '无法核对 PID 1 和网络命名空间（'))
        for label, change, said in cases:
            for action in ('on', 'off', 'status', 'boot-off', 'prepare', 'attach'):
                with self.subTest(label, action=action):
                    self.reset()
                    self.g['os'] = Euid(0)
                    change()
                    self.kernel.calls.clear()
                    before = self.world()
                    with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.invocation}):
                        code, out, err = self.run_entry(None, argv=['xq-proxyctl', action])
                    message = err[len('xq-proxy: '):-1]
                    # Refused before anything is read or changed, and without a hint: nothing seen here
                    # describes the host.
                    self.assertEqual((code, out), (1, ''))
                    self.assertTrue(err.startswith('xq-proxy: ' + said) and err.endswith('\n') and err.count('\n') == 1,
                                    err)
                    self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'controller refused: ' + message)])
                    self.assertEqual(self.kernel.calls, [])
                    self.assertEqual(self.world(), before)
        with self.subTest('the host'):
            self.reset()
            self.g['os'] = Euid(0)
            self.assertEqual(self.g['host_fault'](), None)
            code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status'])
            self.assertEqual((code, err), (0, ''), out)

    def test_the_installed_form_runs_isolated_and_refuses_an_ordinary_account(self):
        if os.geteuid() == 0:
            self.skipTest('needs an account without root: as root this would run the real controller')
        line = CONTROLLER.read_text().split('\n', 1)[0]
        self.assertEqual(line, '#!/usr/bin/python3 -I')
        # What the kernel runs for the installed file: the interpreter, its one argument, the file.
        interpreter, _, argument = line[2:].partition(' ')
        sbin = self.root/'sbin'
        sbin.mkdir()
        installed = sbin/'xq-proxyctl'
        shutil.copyfile(CONTROLLER, installed)
        marker = self.root/'planted-module-ran'
        (sbin/'socket.py').write_text(f'open({str(marker)!r}, "w").close()\nraise SystemExit(42)\n')
        env = {'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(sbin), 'HOME': str(self.root)}
        result = subprocess.run([interpreter, argument, str(installed), 'status'], cwd=sbin, env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, '', 'xq-proxy: ' + NEED_ROOT + '\n'))
        self.assertFalse(marker.exists())
        # Without -I the file's own directory comes first, and a module planted there would run as root.
        result = subprocess.run([interpreter, str(installed), 'status'], cwd=sbin, env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 42)
        self.assertTrue(marker.exists())

    # The control lock.

    def test_the_control_lock_is_roots_alone_and_its_wait_is_bounded(self):
        clock = Clock()
        self.g['time'] = clock
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.as_root('status'), 0, out.getvalue())
        lock = self.lock_dir/'lock'
        self.assertEqual([(stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid)
                          for info in (os.lstat(self.lock_dir), os.lstat(lock))],
                         [(stat.S_IFDIR, 0o700, os.getuid()), (stat.S_IFREG, 0o600, os.getuid())])
        waited = (f'另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 {lock}；请等它结束后重试')
        # A wait without a bound would hang here: the alarm turns it into a failure.
        def unbounded(*_):
            raise AssertionError('the controller waited for the lock without a bound')
        signal.signal(signal.SIGALRM, unbounded)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.SIG_DFL)
        self.addCleanup(signal.alarm, 0)
        signal.alarm(20)
        with open(lock, 'rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            # No subTest here: the first wait without a bound ends the test, and with it the hold.
            for action in ('on', 'off', 'status', 'boot-off'):
                world, clock.slept = self.world(), []
                self.kernel.calls.clear()
                with self.assertRaises(RuntimeError, msg=action) as caught, contextlib.redirect_stdout(io.StringIO()):
                    self.as_root(action)
                self.assertEqual(str(caught.exception), waited, action)
                self.assertAlmostEqual(sum(clock.slept), 60, delta=0.2, msg=action)
                self.assertEqual((self.kernel.calls, self.world()), ([], world), action)
            with self.subTest('prepare and attach, which systemd runs while on() holds the lock'):
                clock.slept = []
                with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.new_start()}), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.as_root('prepare')
                    self.assertIs(self.read_record()['loaded'], False)
                    self.kernel.core = True
                    self.kernel.tun_created()
                    self.as_root('attach')
                self.assertEqual(clock.slept, [])
                self.assertEqual(self.read_record()['invocation'], self.kernel.invocation)
                self.assertIs(self.read_record()['loaded'], True)
            with self.subTest('released while it is waited for'):
                clock.slept = []
                clock.on_sleep = lambda count: count == 5 and fcntl.flock(other, fcntl.LOCK_UN)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.as_root('status'), 0)
                self.assertEqual(len(clock.slept), 5)

    def test_a_controller_that_waits_out_anothers_hold_gives_its_message_alone(self):
        # Another controller holds the lock, an ON or an OFF under way: what is on record is that one's
        # to change, and this one changed nothing. Neither "the last OFF did not complete" nor any other
        # hint read from the record now: the message, which says to retry once the other has ended.
        clock = Clock()
        self.g['time'] = clock
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.as_root('status'), 0)     # the lock, as any command before leaves it
        lock = self.lock_dir/'lock'
        message = LOCK_BUSY.format(lock)
        def unbounded(*_):
            raise AssertionError('the controller waited for the lock without a bound')
        signal.signal(signal.SIGALRM, unbounded)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.SIG_DFL)
        self.addCleanup(signal.alarm, 0)
        signal.alarm(20)
        def off_under_way():
            # Its marker gone, its guard, core and rules still there: what INCOMPLETE_OFF names, once it stops.
            self.enabled.unlink()
            self.patch_state(phase='disabling')
            self.assertEqual(self.g['recovery_hint'](), INCOMPLETE_OFF)
        def on_under_way():
            self.enabled.write_text('on\n')
            self.patch_state(phase='starting')
            self.assertEqual(self.g['recovery_hint'](), OFF_HINT)
        with open(lock, 'rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            # No subTest here: the first wait without a bound ends the test, and with it the hold.
            for label, prepare in (('an OFF under way', off_under_way), ('an ON under way', on_under_way)):
                prepare()
                for action in ('on', 'off', 'status', 'boot-off'):
                    self.syslog.records.clear()
                    clock.slept = []
                    code, out, err = self.run_entry(None, argv=['xq-proxyctl', action])
                    self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + message + '\n'), (label, action))
                    self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: ' + message)])
                    self.assertAlmostEqual(sum(clock.slept), 60, delta=0.2, msg=(label, action))

    def test_a_control_lock_that_is_not_roots_alone_is_refused(self):
        not_alone = (f'控制锁目录 {self.lock_dir} 不是 root 专用的目录（应为 root 所有、权限 0700，且不是符号链接）；'
                     '拒绝执行。核实后删除它再重试（/run 每次启动都会重建）')
        lock = self.lock_dir/'lock'
        elsewhere = self.root/'elsewhere'
        def symlinked_dir():
            elsewhere.mkdir(mode=0o700)
            self.lock_dir.symlink_to(elsewhere)
        def other_owner():
            self.lock_dir.mkdir(mode=0o700)
            self.g['LOCK_OWNER'] = os.getuid() + 1
        def linked_lock():
            self.lock_dir.mkdir(mode=0o700)
            elsewhere.write_text('kept\n')
            lock.symlink_to(elsewhere)
        def fifo_lock():
            self.lock_dir.mkdir(mode=0o700)
            os.mkfifo(lock, 0o600)
        def shared_lock(mode=0o644):
            self.lock_dir.mkdir(mode=0o700)
            lock.write_text('')
            lock.chmod(mode)
        def shared_dir(mode):
            self.lock_dir.mkdir()
            self.lock_dir.chmod(mode)
        file_refused = f'控制锁 {lock} 不是 root 专用的普通文件（应为 root 所有、权限 0600）；拒绝执行'
        cases = (('a link to a directory', symlinked_dir, not_alone),
                 ('open to others', lambda: shared_dir(0o755), not_alone),
                 # Its group is not root alone either: neither to look into, nor to write.
                 ('open to its group', lambda: shared_dir(0o750), not_alone),
                 ('writable by its group', lambda: shared_dir(0o770), not_alone),
                 ('another owner', other_owner, not_alone),
                 ('a regular file in its place', lambda: self.lock_dir.write_text(''), not_alone),
                 ('the lock a link', linked_lock,
                  f'无法打开控制锁 {lock}（Too many levels of symbolic links）；拒绝执行'),
                 ('the lock a FIFO', fifo_lock, file_refused),
                 ('the lock readable by others', shared_lock, file_refused),
                 ('the lock readable by its group', lambda: shared_lock(0o640), file_refused),
                 ('the lock writable by its group', lambda: shared_lock(0o660), file_refused))
        for label, change, refused in cases:
            with self.subTest(label):
                self.reset()
                # As /run has it before any controller ran (the record of the core's start is in it).
                shutil.rmtree(self.lock_dir)
                shutil.rmtree(elsewhere, ignore_errors=True)
                if os.path.lexists(elsewhere):
                    elsewhere.unlink()
                change()
                self.kernel.calls.clear()
                with self.assertRaises(RuntimeError) as caught:
                    self.as_root('status')
                self.assertEqual(str(caught.exception), refused)
                self.assertEqual(self.kernel.calls, [])
                if refused == not_alone:
                    # Nor do prepare and attach, which keep the core start record beside the lock,
                    # write or read anything there.
                    for action in ('prepare', 'attach'):
                        listed = sorted(os.listdir(self.lock_dir)) if os.path.isdir(self.lock_dir) else None
                        with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.invocation}), \
                                self.assertRaises(RuntimeError) as caught:
                            self.as_root(action)
                        self.assertEqual(str(caught.exception), refused, action)
                        self.assertEqual(sorted(os.listdir(self.lock_dir)) if os.path.isdir(self.lock_dir) else None,
                                         listed, action)
                        self.assertEqual(self.mutations(), [], action)
                if label == 'the lock a link':
                    self.assertEqual(elsewhere.read_text(), 'kept\n')
                if os.path.islink(self.lock_dir):
                    self.lock_dir.unlink()
                else:
                    shutil.rmtree(self.lock_dir, ignore_errors=True)
                    if os.path.lexists(self.lock_dir):
                        self.lock_dir.unlink()

    # The privileged DNS entry.

    def unit(self, ambient=CORE_CAPS, bounding=CORE_CAPS, **values):
        self.kernel.unit.update(AmbientCapabilities=ambient, CapabilityBoundingSet=bounding, **values)

    def threshold(self, value):
        path = self.sysctl/'ipv4'/'ip_unprivileged_port_start'
        if value is None:
            path.unlink()
        else:
            path.write_text(value)

    def test_clean_on_refuses_an_entry_that_is_not_the_cores_alone(self):
        older = 'cap_net_admin cap_net_raw'         # the unit of every version before the entry moved
        try:
            int('many\n')
        except ValueError as exc:
            unreadable = (f'无法读取 net.ipv4.ip_unprivileged_port_start（{exc}），'
                          '无法确认 DNS 入口只属于代理核心')
        cases = (('threshold at the entry', lambda: self.threshold('40\n'), THRESHOLD_FAULT.format(40)),
                 ('every port unprivileged', lambda: self.threshold('0\n'), THRESHOLD_FAULT.format(0)),
                 ('threshold unreadable', lambda: self.threshold('many\n'), unreadable),
                 ('the unit of an older version', lambda: self.unit(older, older),
                  UNIT_FAULT.format('AmbientCapabilities、CapabilityBoundingSet')),
                 ('bounding set without it', lambda: self.unit(bounding=older), UNIT_FAULT.format('CapabilityBoundingSet')),
                 ('systemd cannot answer',
                  lambda: setattr(self.kernel, 'unit_show_error', (1, 'Failed to connect to bus: No such file or directory')),
                  '无法读取 xq-proxy.service 的单元设置：Failed to connect to bus: No such file or directory'),
                 ('both', lambda: (self.threshold('40\n'), self.unit(older, CORE_CAPS)),
                  THRESHOLD_FAULT.format(40) + '；' + UNIT_FAULT.format('AmbientCapabilities')),
                 # The unit of the version before 2026-11-28: no prepare, so no record of the core's start.
                 ('a unit without prepare', lambda: self.unit(ExecStartPreEx=[]),
                  HOOK_MISSING.format('ExecStartPre', 'prepare') + UNIT_REMEDY),
                 ('prepare without +', lambda: self.unit(ExecStartPreEx=[HOOK.format('prepare', '')]),
                  HOOK_MISSING.format('ExecStartPre', 'prepare') + UNIT_REMEDY),
                 ('prepare of another controller', lambda: self.unit(ExecStartPreEx=[
                     HOOK.format('prepare', 'privileged').replace('/usr/local/sbin/', '/tmp/', 1)]),
                  HOOK_MISSING.format('ExecStartPre', 'prepare') + UNIT_REMEDY),
                 ('attach whose failure is ignored', lambda: self.unit(ExecStartPostEx=[
                     HOOK.format('attach', 'ignore-failure privileged')]),
                  HOOK_MISSING.format('ExecStartPost', 'attach') + UNIT_REMEDY),
                 ('attach as the core\'s user', lambda: self.unit(ExecStartPostEx=[HOOK.format('attach', '')]),
                  HOOK_MISSING.format('ExecStartPost', 'attach') + UNIT_REMEDY),
                 ('the unit file changed and not reloaded', lambda: self.unit(NeedDaemonReload='yes'),
                  NOT_RELOADED.format('yes') + UNIT_REMEDY),
                 ('the oldest unit, not reloaded', lambda: self.unit(older, CORE_CAPS, NeedDaemonReload='yes',
                                                                      ExecStartPreEx=[]),
                  UNIT_FAULT.format('AmbientCapabilities')[:-len(UNIT_REMEDY)] + '；'
                  + HOOK_MISSING.format('ExecStartPre', 'prepare') + '；' + NOT_RELOADED.format('yes') + UNIT_REMEDY))
        for label, change, cause in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                change()
                self.assert_clean_on_refused(cause)
                self.assertEqual((self.kernel.handshakes, self.kernel.checked), ([], []))
        for label, value in (('one above the entry', '41\n'), ('a kernel without the sysctl', None)):
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.threshold(value)
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
        with self.subTest('a hook beside others of its kind'):
            # systemd shows one line per command; ours may be any of them.
            self.reset()
            self.make_off()
            self.unit(ExecStartPreEx=[HOOK.format('check', '').replace('xq-proxyctl', 'other'),
                                      HOOK.format('prepare', 'privileged')])
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)

    def test_first_on_over_residue_refuses_an_entry_other_uids_could_bind(self):
        # Without an ON marker there is no entry of the core's to take back: refused like a clean ON's.
        self.make_off()
        self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state, dns_active=False)
        self.threshold('40\n')
        self.assert_on_refused(THRESHOLD_FAULT.format(40))
        self.assertEqual(self.kernel.handshakes, [])

    def test_a_runtime_marker_left_behind_keeps_a_first_on_on_the_clean_path(self):
        self.make_off()
        self.runtime.write_text('on\n')
        self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
        before = self.world()
        with self.assertRaises(RuntimeError) as caught:
            self.capture('on')
        # Refused as a clean OFF refuses: before the first change, and saying so.
        self.assertEqual(str(caught.exception), KARING_FAILED + REFUSED + UNCHANGED)
        self.assertEqual((self.mutations(), self.world()), ([], before))
        # Nor is it named an OFF that did not complete: the marker alone keeps no ON from this path.
        code, out, err = self.run_entry('on')
        self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + KARING_FAILED + REFUSED + UNCHANGED + '\n'))
        self.assertEqual(self.g['recovery_hint'](), None)
        # Beside a rule of this feature's it is: OFF is the way on.
        self.add_rules('-4', LEGACY_RULE)
        self.assertEqual(self.g['recovery_hint'](), INCOMPLETE_OFF)
        self.kernel.rules4.remove(LEGACY_RULE)
        self.kernel.karing_connect_error = None
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_status_names_what_keeps_the_entry_from_the_core_before_a_stopped_core(self):
        self.threshold('40\n')
        self.kernel.core = False
        self.kernel.tun_gone()
        result, output = self.capture('status')
        issues = [line[len('检查异常：'):] for line in output.splitlines() if line.startswith('检查异常：')]
        self.assertEqual(result, 1, output)
        self.assertEqual(issues[:2], [THRESHOLD_FAULT.format(40), '代理核心未运行'])
        # An ON that has not completed comes first, the unit's capability with the threshold.
        self.unit(bounding='cap_net_admin cap_net_raw')
        self.patch_state(phase='starting')
        result, output = self.capture('status')
        issues = [line[len('检查异常：'):] for line in output.splitlines() if line.startswith('检查异常：')]
        self.assertEqual(issues[:4], [NOT_COMPLETE, THRESHOLD_FAULT.format(40),
                                      UNIT_FAULT.format('CapabilityBoundingSet'), '代理核心未运行'])
        # OFF does not use the entry: neither is residue.
        self.capture('off')
        result, output = self.capture('status')
        self.assertEqual(result, 0, output)

    def test_repeated_on_keeps_the_entry_under_a_lowered_threshold_and_says_so(self):
        # Refusing would only keep a core started again from taking back its own entry.
        self.threshold('0\n')
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 1, output)
        self.assertIn('检查异常：' + THRESHOLD_FAULT.format(0), output)
        self.assertEqual(self.kernel.main_pid, pid)
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertEqual(self.load_state()['phase'], 'active')

    def test_repeated_on_refuses_a_unit_that_cannot_bind_the_entry(self):
        older = 'cap_net_admin cap_net_raw'
        with self.subTest('the full guard on record: nothing is changed'):
            self.unit(older, older)
            self.assert_on_refused(UNIT_FAULT.format('AmbientCapabilities、CapabilityBoundingSet'))
        with self.subTest('upgraded while ON, the unit not yet: refused before it would restart the core'):
            # The core runs without a record of its start, so this ON would restart it, and a start
            # without prepare could never be confirmed.
            self.reset()
            self.record.unlink()
            self.unit(ExecStartPreEx=[])
            self.assert_on_refused(HOOK_MISSING.format('ExecStartPre', 'prepare') + UNIT_REMEDY)
        with self.subTest('the guard lost: the block-only guard first'):
            self.reset()
            self.lose_guard('table deleted')
            self.unit(ambient=older)
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), PENDING + UNIT_FAULT.format('AmbientCapabilities') + '。'
                             + BLOCKING + BLOCKING_WAYS)
            self.assertTrue(self.kernel.guard)
            self.assertNotIn('dns_nat_output', chains(self.kernel.table))
            self.assertNotIn(RESTART, self.kernel.calls)
            self.unit()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)

    # The entry moved: from 1053, which every controller before used and none recorded, to 40.

    def older_controllers_on(self, mappings=2):
        """A healthy ON as the controllers before the move left it: their guard loaded and on
        record without a source digest, a core on 127.0.0.1:1053, mappings to it, no entry recorded;
        their three rules, their running digests and no record of the core's start."""
        old = self.kernel.table
        for word in ('sport 40 ', 'dport 40 ', '@th,240,16 40 '):
            old = old.replace(word, word.replace('40', '1053'))
        old = old.replace('127.0.0.1:40\n', '127.0.0.1:1053\n')
        self.assertEqual(old.count('1053'), 8)
        self.kernel.table = old
        config = json.loads(self.config.read_text())
        for inbound in config['inbounds']:
            if inbound.get('listen_port') == 40:
                inbound['listen_port'] = 1053
        self.config.write_text(json.dumps(config, indent=2) + '\n')
        self.state.update(guard_digest=sha256(old), running_config_digest=sha256(self.config.read_bytes()),
                          running_core_digest=sha256(self.core_binary.read_bytes()))
        for key in ('guard_source', 'dns_port'):
            del self.state[key]
        self.save(self.state)
        self.record.unlink()
        self.kernel.rules4 = [dict(rule) for rule in RULES4 if rule['priority'] not in (*RESERVED4[:8], 18402)]
        self.add_rules('-4', LEGACY_RULE)
        self.kernel.rules6 = [dict(LOCAL_RULE), dict(LEGACY_RULE), dict(MAIN_RULE)]
        # ss is asked for port 40: the old core is not there.
        self.kernel.listening = {'-t': False, '-u': False}
        attach = self.kernel.on_restart
        def new_core():
            self.kernel.listening = {'-t': True, '-u': True}
            attach()
        self.kernel.on_restart = new_core
        self.kernel.zone_entries = [LEGACY_ENTRY.format(mark=DNS_MARK)] * mappings

    def assert_moved_before_the_full_guard(self, loads=0):
        """The first load is the block-only form, the mappings are gone before the next (the full one)."""
        self.assertNotIn('dns_nat_output', chains(self.kernel.loads[loads]))
        self.assertIn('dns_nat_output', chains(self.kernel.loads[loads + 1]))
        self.assertIn('th dport 53 ct mark set ct mark | 0x2000000 dnat ip to 127.0.0.1:40\n', self.kernel.loads[loads + 1])
        nft = [index for index, call in enumerate(self.kernel.calls) if call == ('nft','-f','-')]
        deletes = [index for index, call in enumerate(self.kernel.calls)
                   if call[1:] == CONNTRACK_DELETE and index > nft[loads]]
        self.assertTrue(deletes)
        self.assertTrue(all(index < nft[loads + 1] for index in deletes), (nft, deletes))
        self.assertEqual([entry for entry in self.kernel.zone_entries if 'sport=1053' in entry], [])

    def test_status_names_an_entry_still_to_be_moved(self):
        self.older_controllers_on()
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn('检查异常：' + MOVE_PENDING, output)
        self.assertIn('检查异常：' + STALE_GUARD, output)
        # The loaded guard of the controllers before translates to their entry, and status says so.
        self.assertIn('DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:1053 → 代理 DoH；WSL 继续管理 resolver', output)

    def test_on_moves_the_mappings_off_the_old_entry_before_the_new_guard(self):
        self.older_controllers_on()
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assert_moved_before_the_full_guard()
        state = self.load_state()
        self.assertEqual((state['dns_port'], state['phase'], state['dns_active']), (40, 'active', True))
        # The core is started again on the new entry, although it was running; the move alone says so.
        self.assertEqual(self.kernel.calls.count(RESTART), 1)
        endpoint = (state['host'], state['interface'], state['uid'])
        self.assertEqual(self.g['core_faults'](state, endpoint), [])
        self.assertEqual(self.g['core_faults'](state, endpoint, 1053), ['DNS 入口已从 127.0.0.1:1053 改为 127.0.0.1:40'])
        self.assertNotEqual(self.kernel.main_pid, pid)
        self.assertIn((syslog.LOG_INFO, MOVE_EVENT), self.syslog.records)
        self.assertNotIn(MOVE_PENDING, output)
        # Upgraded while ON in one xq_proxyon: this version's rules in place of the older ones, the
        # start of the new core recorded and confirmed, nothing of the older digests left.
        self.assertEqual((self.kernel.rules4, self.kernel.rules6), (RULES4, RULES6))
        self.assertEqual((self.read_record()['invocation'], self.read_record()['loaded']), (self.kernel.invocation, True))
        self.assertFalse({'running_config_digest', 'running_core_digest'} & set(state))

    def test_an_older_controllers_off_residue_is_moved_once_the_checks_have_passed(self):
        self.older_controllers_on()
        # Its OFF stopped after the routes: no ON marker, its guard and mappings left.
        self.enabled.unlink()
        self.runtime.unlink()
        self.kernel.core = False
        self.kernel.tun_gone()
        self.kernel.forget_routes()
        self.patch_state(phase='disabling')
        with self.subTest('a check refuses: nothing is loaded'):
            self.kernel.main_routes.append({'dst': '172.30.255.0/30', 'dev': 'eth9'})
            with self.assertRaisesRegex(RuntimeError, 'TUN subnet overlaps an existing route'):
                self.capture('on')
            self.assertEqual(self.kernel.loads, [])
            self.assertEqual(len(self.kernel.zone_entries), 2)
            self.kernel.main_routes.pop()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assert_moved_before_the_full_guard()
        self.assertEqual(self.load_state()['dns_port'], 40)

    def test_a_move_that_cannot_delete_stays_block_only_and_both_ways_finish_it(self):
        for way in ('on', 'off', 'boot-off'):
            with self.subTest(way):
                self.reset()
                self.older_controllers_on()
                self.kernel.delete_error = (1, 'conntrack v1.4.8 (conntrack-tools): Operation failed: Operation not permitted')
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('on')
                message = str(caught.exception)
                self.assertTrue(message.startswith(PENDING + '清理本功能 DNS conntrack 失败：删除 3 次后仍有 2 条映射；guard 保留：'),
                                message)
                self.assertTrue(message.endswith('。' + BLOCKING + BLOCKING_WAYS), message)
                self.assertEqual(len(self.kernel.loads), 1)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                self.assertNotIn(RESTART, self.kernel.calls)
                state = self.load_state()
                self.assertEqual((state['dns_active'], state['phase'], 'dns_port' in state), (False, 'starting', False))
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('检查异常：' + PENDING + BLOCKING + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭', output)
                self.assertIn('检查异常：' + MOVE_PENDING, output)
                self.kernel.delete_error = None
                if way == 'on':
                    result, output = self.capture('on')
                    self.assertEqual(result, 0, output)
                    self.assert_moved_before_the_full_guard(loads=1)
                    self.assertEqual(self.load_state()['dns_port'], 40)
                else:
                    result, output = self.capture('off', from_boot=way == 'boot-off')
                    self.assertEqual(result, 0, output)
                    self.assertEqual(self.kernel.zone_entries, [])
                    self.assertFalse(self.kernel.guard)

    def test_off_and_boot_off_delete_mappings_to_either_entry(self):
        for from_boot in (False, True):
            for label, older in (('recorded by an older controller', True), ('recorded by this one', False)):
                with self.subTest(label, boot=from_boot):
                    self.reset()
                    if older:
                        self.older_controllers_on(mappings=1)
                    self.kernel.zone_entries = [LEGACY_ENTRY.format(mark=DNS_MARK), ZONE_ENTRY.format(mark=DNS_MARK)]
                    result, output = self.capture('off', from_boot=from_boot)
                    self.assertEqual(result, 0, output)
                    self.assertEqual(self.kernel.zone_entries, [])
                    self.assertFalse(self.kernel.guard)
                    self.assertEqual(self.load_state()['phase'], 'off')

    # status: what an ON that has not completed, and its runtime marker, look like; exit codes.

    def test_status_says_an_on_has_not_completed_until_attach_has_seen_its_core(self):
        with self.subTest('a first ON whose core does not come up'):
            self.make_off()
            def taken():
                self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER)
                self.original['attach']()
            self.kernel.on_restart = taken
            with self.assertRaises(RuntimeError):
                self.capture('on')
            self.assertEqual(self.load_state()['phase'], 'starting')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            issues = [line for line in output.splitlines() if line.startswith('检查异常：')]
            self.assertEqual(issues[0], '检查异常：' + NOT_COMPLETE)
            self.kernel.foreign_listeners.clear()
            self.kernel.on_restart = self.original['attach']
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertEqual(self.load_state()['phase'], 'active')
        with self.subTest('systemd starts the core of a failed ON again on its own'):
            # Restart=on-failure: the core runs and attach confirmed it, but that completes no ON.
            self.reset()
            self.make_off()
            self.kernel.on_restart = taken
            with self.assertRaises(RuntimeError):
                self.capture('on')
            self.kernel.foreign_listeners.clear()
            self.kernel.holders.clear()
            self.started()
            self.attach()
            self.assertEqual(self.load_state()['phase'], 'starting')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                             ['检查异常：' + RESTARTED])
            # xq_proxyon completes it, keeping the core systemd started.
            self.kernel.calls.clear()
            pid = self.kernel.main_pid
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertNotIn(RESTART, self.kernel.calls)
            self.assertEqual((self.kernel.main_pid, self.load_state()['phase']), (pid, 'active'))
        for label, phase, change, said in (
                ('an ON stopped once the start of its core was confirmed', 'starting', lambda: None, [RESTARTED]),
                ('an ON stopped before attach confirmed the start of its core', 'starting',
                 lambda: self.write_record(loaded=False), [NOT_COMPLETE, UNCONFIRMED]),
                ('recorded by an older controller that did not complete', 'off', self.record.unlink,
                 [NOT_COMPLETE, NO_RECORD])):
            with self.subTest(label):
                self.reset()
                self.patch_state(phase=phase)
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                                 ['检查异常：' + line for line in said])
        with self.subTest('no phase recorded at all'):
            self.reset()
            del self.state['phase']
            self.save(self.state)
            self.assertEqual(self.capture('status')[0], 1)

    def test_status_exit_codes_and_the_runtime_marker(self):
        self.assertEqual(self.capture('status')[0], 0)
        self.runtime.unlink()
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn(f'检查异常：运行期标记 {self.runtime} 缺失（新开的 Bash 不会清除旧的代理环境变量）', output)
        self.assertEqual(self.capture('on')[0], 0)
        self.assertEqual(self.runtime.read_text(), 'on\n')
        self.assertEqual(stat.S_IMODE(self.runtime.stat().st_mode), 0o644)     # proxy.bash reads it as the user
        self.assertEqual(self.capture('off')[0], 0)
        self.assertFalse(os.path.lexists(self.runtime))
        self.runtime.write_text('on\n')
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn('代理状态：OFF，但存在残留配置', output)
        self.assertIn(f'检查异常：OFF 状态仍有运行期标记 {self.runtime}（新开的 Bash 仍按 ON 清除代理环境变量）', output)
        self.assertEqual(self.capture('off')[0], 0)
        self.assertEqual(self.capture('status')[0], 0)

    # First-time installer: it executes this controller's source to render its kernel probes.

    def installer(self):
        """install.py's namespace, live (its functions' globals), as an offline test can patch it."""
        loaded = runpy.run_path(str(Path(__file__).with_name('install.py')), run_name='offline_installer_test')
        return loaded['command'].__globals__

    def test_installer_runs_isolated_and_gives_commands_nothing_of_the_caller(self):
        self.assertEqual(Path(__file__).with_name('install.py').read_text().split('\n', 1)[0], '#!/usr/bin/python3 -I')
        installer = self.installer()
        calls = []
        def record(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        installer['subprocess'] = SimpleNamespace(run=record, TimeoutExpired=subprocess.TimeoutExpired)
        installer['command']('true')
        (args, kwargs), = calls
        self.assertEqual(args[1:], [])
        self.assertTrue(os.path.isabs(args[0]))
        self.assertEqual(kwargs, {'input': None, 'text': True, 'capture_output': True, 'timeout': 30, 'cwd': '/',
                                  'env': {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'},
                                  'close_fds': True})

    def test_installer_requires_the_core_unit_to_bind_the_privileged_entry(self):
        installer = self.installer()
        issue = installer['unit_capability_issue']
        shipped = Path(__file__).with_name('xq-proxy.service').read_text()
        self.assertIsNone(issue(shipped))
        bounding = 'CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE\n'
        self.assertIn(bounding, shipped)
        for label, text, said in (
                ('the unit of every version before', shipped.replace(' CAP_NET_BIND_SERVICE', ''),
                 'xq-proxy.service AmbientCapabilities= lacks CAP_NET_BIND_SERVICE'),
                ('bounding set without it', shipped.replace(bounding, 'CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW\n'),
                 'xq-proxy.service CapabilityBoundingSet= lacks CAP_NET_BIND_SERVICE'),
                ('an inverted set', shipped.replace(bounding, 'CapabilityBoundingSet=~CAP_SYS_ADMIN\n'),
                 'xq-proxy.service must set CapabilityBoundingSet= exactly once, as a plain list'),
                ('set twice', shipped.replace(bounding, bounding + 'CapabilityBoundingSet=\n'),
                 'xq-proxy.service must set CapabilityBoundingSet= exactly once, as a plain list')):
            with self.subTest(label):
                self.assertEqual(issue(text), said)
        # read_sources() refuses such a unit before anything is installed.
        source = self.root/'source'
        source.mkdir()
        shutil.copyfile(CONTROLLER, source/'xq-proxyctl')
        for name in ('xq-proxy.service', 'xq-proxy-boot.service', 'proxy.bash'):
            shutil.copyfile(Path(__file__).with_name(name), source/name)
        (source/'xq-proxy.service').write_text(shipped.replace(' CAP_NET_BIND_SERVICE', ''))
        checked = []
        def command(name, *args, check=True, data=None):
            checked.append((name, *args))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        installer.update(SOURCE=source, command=command)
        with self.assertRaisesRegex(RuntimeError, re.escape('The archived core unit cannot bind the DNS entry: '
                                                            'xq-proxy.service AmbientCapabilities= lacks CAP_NET_BIND_SERVICE.')):
            installer['read_sources']()
        self.assertEqual(checked, [('bash', '-n')])
        shutil.copyfile(Path(__file__).with_name('xq-proxy.service'), source/'xq-proxy.service')
        self.assertEqual(sorted(installer['read_sources']()), sorted(['xq-proxyctl', 'xq-proxy.service',
                                                                     'xq-proxy-boot.service', 'proxy.bash']))
        # After daemon-reload: the unit as systemd shows it, in its lower case.
        shown = {}
        def systemctl(name, *args, check=True, data=None):
            self.assertEqual((name, *args), ('systemctl', 'show', '--property=AmbientCapabilities',
                                             '--property=CapabilityBoundingSet', 'xq-proxy.service'))
            return SimpleNamespace(**{'stdout': '', 'stderr': '', 'returncode': 0, **shown})
        installer['command'] = systemctl
        for out, said in ((f'AmbientCapabilities={CORE_CAPS}\nCapabilityBoundingSet={CORE_CAPS}\n', None),
                          ('CapabilityBoundingSet=cap_net_admin cap_net_raw\nAmbientCapabilities=cap_net_admin cap_net_raw\n',
                           'the loaded xq-proxy.service AmbientCapabilities lacks CAP_NET_BIND_SERVICE'),
                          (f'AmbientCapabilities={CORE_CAPS}\nCapabilityBoundingSet=cap_net_bind_service\n',
                           'the loaded xq-proxy.service CapabilityBoundingSet lacks CAP_NET_ADMIN CAP_NET_RAW')):
            with self.subTest(out):
                shown.update(stdout=out)
                self.assertEqual(installer['loaded_unit_issue'](), said)

    def test_installer_takes_the_entry_tools_and_routing_from_this_controller(self):
        installer = self.installer()
        scope = installer['controller_scope'](CONTROLLER.read_bytes())
        self.assertEqual(scope['DNS_PORT'], 40)
        self.assertEqual([scope[name] for name in installer['CONTROLLER_TOOLS']],
                         ['/usr/sbin/ip', '/usr/sbin/nft', '/usr/bin/ss', '/usr/bin/systemctl', '/usr/sbin/runuser',
                          '/usr/bin/python3', '/usr/sbin/conntrack'])
        # Each one by its absolute path, and executable: none found through PATH.
        tools = self.root/'tools'
        tools.mkdir()
        fake = {}
        for name in installer['CONTROLLER_TOOLS']:
            fake[name] = str(tools/name.lower())
            Path(fake[name]).write_text('#!/bin/sh\n')
            Path(fake[name]).chmod(0o755)
        Path(fake['NFT']).chmod(0o644)
        Path(fake['CONNTRACK']).unlink()
        fake['SS'] = 'ss'
        self.assertEqual(installer['missing_tools'](fake),
                         [fake['NFT'], 'ss', fake['CONNTRACK'] + ' (package conntrack)'])
        # The routing ON adds, from the controller's own words, in a network namespace of its own.
        argv = installer['routing_probe'](scope)
        self.assertEqual(argv[:5], ['unshare', '--net', '--', '/bin/sh', '-c'])
        self.assertEqual(argv[5].splitlines(), [
            'set -e', '/usr/sbin/ip -4 route add blackhole default metric 32760 table 20260',
            '/usr/sbin/ip -6 route add unreachable default metric 1024 table 20260',
            '/usr/sbin/ip -4 rule add pref 18388 iif lo ipproto udp dport 53 lookup 20260',
            '/usr/sbin/ip -4 rule add pref 18389 iif lo ipproto tcp dport 53 lookup 20260',
            '/usr/sbin/ip -4 rule add pref 18390 iif lo to 10.0.0.0/8 lookup main',
            '/usr/sbin/ip -4 rule add pref 18391 iif lo to 172.16.0.0/12 lookup main',
            '/usr/sbin/ip -4 rule add pref 18392 iif lo to 192.168.0.0/16 lookup main',
            '/usr/sbin/ip -4 rule add pref 18393 iif lo to 169.254.0.0/16 lookup main',
            '/usr/sbin/ip -4 rule add pref 18394 iif lo to 224.0.0.0/4 lookup main',
            '/usr/sbin/ip -4 rule add pref 18395 iif lo to 255.255.255.255/32 lookup main',
            '/usr/sbin/ip -4 rule add pref 18400 iif xq-tun lookup main',
            '/usr/sbin/ip -4 rule add pref 18401 uidrange 0-0 lookup main',
            '/usr/sbin/ip -4 rule add pref 18402 iif lo lookup 20260',
            '/usr/sbin/ip -6 rule add pref 18388 iif lo ipproto udp dport 53 unreachable',
            '/usr/sbin/ip -6 rule add pref 18389 iif lo ipproto tcp dport 53 unreachable',
            '/usr/sbin/ip -6 rule add pref 18390 iif lo to fc00::/7 lookup main',
            '/usr/sbin/ip -6 rule add pref 18391 iif lo to fe80::/10 lookup main',
            '/usr/sbin/ip -6 rule add pref 18392 iif lo to ff00::/8 lookup main',
            '/usr/sbin/ip -6 rule add pref 18402 iif lo lookup 20260'])
        self.assertEqual([line for line in installer['routing_probe'](scope, ipv6=False)[5].splitlines() if ' -6 ' in line], [])
        # This kernel takes it, in a user and network namespace of the test's own: nothing of the host's changes.
        try:
            result = subprocess.run(['/usr/bin/unshare', '--user', '--map-root-user', *argv[1:]], capture_output=True,
                                    text=True, timeout=30, cwd='/', env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
        except FileNotFoundError:
            self.skipTest('no unshare')
        if result.stderr.startswith('unshare:'):
            self.skipTest('no user namespace for the routing probe: ' + result.stderr.strip())
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        broken = argv[5].replace('uidrange 0-0', 'uidrange 0-x')
        result = subprocess.run(['/usr/bin/unshare', '--user', '--map-root-user', *argv[1:5], broken], capture_output=True,
                                text=True, timeout=30, cwd='/', env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
        self.assertNotEqual(result.returncode, 0)

    def test_installer_checks_the_entry_port_threshold_and_the_resolver_as_the_controller(self):
        installer = self.installer()
        scope = installer['controller_scope'](CONTROLLER.read_bytes())
        sysctl = self.root/'proc-sys-net'
        (sysctl/'ipv4').mkdir(parents=True)
        path = sysctl/'ipv4'/'ip_unprivileged_port_start'
        lowered = ('net.ipv4.ip_unprivileged_port_start is {}: any user could bind the DNS entry 127.0.0.1:40. '
                   'Restore a value above 40 (the kernel default is 1024) first.')
        try:
            int('x\n')
        except ValueError as exc:
            unreadable = f'Cannot read net.ipv4.ip_unprivileged_port_start ({exc}).'
        for value, said in (('1024\n', None), ('41\n', None), ('40\n', lowered.format(40)), ('0\n', lowered.format(0)),
                            ('x\n', unreadable)):
            with self.subTest(threshold=value):
                path.write_text(value)
                self.assertEqual(installer['threshold_issue'](40, sysctl), said)
        path.unlink()
        self.assertIsNone(installer['threshold_issue'](40, sysctl))
        no_nameserver = 'The current resolver has no nameserver glibc accepts; establish normal OFF DNS first.'
        stale = 'Stale XQ TUN DNS found. Restore the original resolver with the previous setup before installing.'
        no_ipv4 = ('glibc asks no IPv4 nameserver among the first 3 of the current resolver; ON intercepts IPv4 '
                   'DNS only and blocks IPv6. Establish normal IPv4 OFF DNS first.')
        for data, said in ((b'nameserver 10.255.255.254\n', None),
                           (b'nameserver ::ffff:9.9.9.9\n', None),
                           (b'nameserver fd00::53\nnameserver 9.9.9.9\n', None),
                           (b' nameserver 10.255.255.254\n', no_nameserver),
                           (b'nameserver 10.255.255.254\r\n', no_nameserver),
                           (b'nameserver fd00::1\nnameserver fd00::2\nnameserver fd00::3\nnameserver 9.9.9.9\n', no_ipv4),
                           (b'nameserver 0.0.0.0\n', 'The current resolver contains an unusable nameserver address.'),
                           (b'nameserver 172.30.255.2\n', stale), (b'nameserver ::ffff:172.30.255.2\n', stale),
                           (self.managed, stale), (b'# Managed by xq-proxy\nnameserver 9.9.9.9\n', stale)):
            with self.subTest(resolver=data):
                self.assertEqual(installer['resolver_issue'](scope, data), said)

    def test_installer_counts_every_trace_of_a_deployment_as_a_conflict(self):
        installer = self.installer()
        scope = installer['controller_scope'](CONTROLLER.read_bytes())
        paths = installer['deployment_paths'](Path('/home/someone'), scope)
        for path in ('/usr/local/sbin/xq-proxyctl', '/home/someone/.config/xq/proxy.bash', '/run/xq-proxy-enabled',
                     '/run/xq-proxyctl', '/run/lock/xq-proxy.lock', '/etc/systemd/system/xq-proxy.service',
                     '/etc/systemd/system/xq-proxy.service.d', '/etc/systemd/system/xq-proxy-boot.service',
                     '/etc/systemd/system/multi-user.target.wants/xq-proxy-boot.service'):
            with self.subTest(path):
                self.assertIn(Path(path), paths)

    def test_installer_renders_both_guards_from_this_controller(self):
        installer = runpy.run_path(str(Path(__file__).with_name('install.py')), run_name='offline_installer_test')
        probes = installer['guard_probes'](CONTROLLER.read_bytes(), '172.21.32.1', 'eth0', 'xq_install_probe_1')
        expected = [self.g['guard_text']({'uid': 0, 'host': '172.21.32.1', 'interface': 'eth0'}, dns_active=active)
                    for active in (True, False)]
        self.assertEqual(probes, [text.replace('table inet xq_proxy {', 'table inet xq_install_probe_1 {', 1)
                                  for text in expected])
        self.assertTrue(all(probe.startswith('table inet xq_install_probe_1 {\n') for probe in probes))

    # Revision A (2026-12): what the Docker and VPS schemes do that this one lacked.

    def test_clean_on_refuses_when_karing_cannot_carry_the_cores_dns_path(self):
        # Karing answers its greeting while its node is dead or its subscription has expired: the
        # CONNECT is often still granted, and only TLS or the DoH answer fail. Each stage refuses a
        # first ON from a clean OFF, with its own words, and changes nothing.
        target = 'cloudflare-dns.com（1.1.1.1:443）'
        connect = 'Karing 172.21.32.1:4066 没有接受到 ' + target + ' 的代理连接：'
        tls = '经 Karing 与 ' + target + ' 的 TLS 失败（节点不可用、订阅失效或被拦截）：'
        doh = '经 Karing 向 ' + target + ' 的 DoH 查询没有得到应答：'
        def http(status, body=b''):
            return lambda query: b'HTTP/1.1 ' + status + b'\r\n\r\n' + body
        def answer(flags, answers, ident=None, rr=b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x01\x2c\x00\x04\x60\x07\x80\xc6'):
            return lambda query: (b'HTTP/1.1 200 OK\r\n\r\n' + (ident or query[:2])
                                  + struct.pack('!HHHHH', flags, 1, answers, 0, 0) + query[12:] + rr)
        cases = (('CONNECT refused', {'connect_reply': b'\x05\x05\x00\x01' + bytes(6)}, connect + 'SOCKS5 CONNECT reply code 5'),
                 ('CONNECT reply not SOCKS5', {'connect_reply': b'HTTP'}, connect + 'malformed SOCKS5 CONNECT reply 48545450'),
                 ('CONNECT reply wrong SOCKS version', {'connect_reply': b'\x04\x00\x00\x01' + bytes(6)},
                  connect + 'malformed SOCKS5 CONNECT reply 04000001'),
                 ('CONNECT reply non-zero RSV', {'connect_reply': b'\x05\x00\x01\x01' + bytes(6)},
                  connect + 'malformed SOCKS5 CONNECT reply 05000101'),
                 ('CONNECT reply cut short', {'connect_reply': b'\x05\x00\x00\x01\x01'}, connect + 'EOFError: connection closed'),
                 ('CONNECT unanswered', {'connect_reply': TimeoutError('timed out')}, connect + 'TimeoutError: timed out'),
                 ('unknown address type', {'connect_reply': b'\x05\x00\x00\x09' + bytes(6)}, connect + 'SOCKS5 CONNECT reply address type 9'),
                 ('TLS certificate', {'tls_error': ssl.SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed')},
                  tls + 'SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed'),
                 ('TLS reset by a dead node', {'tls_error': ConnectionResetError(104, 'Connection reset by peer')},
                  tls + 'ConnectionResetError: [Errno 104] Connection reset by peer'),
                 ('TLS unanswered', {'tls_error': TimeoutError('_ssl.c:989: The handshake operation timed out')},
                  tls + 'TimeoutError: _ssl.c:989: The handshake operation timed out'),
                 ('HTTP error', {'doh_reply': http(b'502 Bad Gateway')}, doh + 'DoH HTTP status HTTP/1.1 502 Bad Gateway'),
                 ('HTTP 200 without header terminator', {'doh_reply': b'HTTP/1.1 200 OK\r\n'},
                  doh + 'DoH HTTP status HTTP/1.1 200 OK'),
                 ('no reply', {'doh_reply': b''}, doh + 'DoH HTTP status (no reply)'),
                 ('answer to another query', {'doh_reply': answer(0x8180, 1, ident=b'\x00\x00')},
                  doh + 'DoH reply is not the answer to this query'),
                 ('query echoed (QR=0)', {'doh_reply': answer(0x0180, 1)},
                  doh + 'DoH reply carries no answer (flags 0180)'),
                 ('truncated flag (TC=1)', {'doh_reply': answer(0x8380, 1)},
                  doh + 'DoH reply carries no answer (flags 8380)'),
                 ('SERVFAIL with CNAME record', {'doh_reply': answer(0x8182, 1)},
                  doh + 'DoH reply carries no answer (flags 8182)'),
                 ('no answer record', {'doh_reply': answer(0x8180, 0, rr=b'')},
                  doh + 'DoH reply carries no answer (flags 8180)'),
                 ('body cut short before RR', {'doh_reply': answer(0x8180, 1, rr=b'')},
                  doh + 'DoH reply body was truncated'))
        for label, upstream, reason in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                vars(self.kernel).update(upstream)
                self.assert_clean_on_refused(reason)
                (attempt,) = self.kernel.handshakes
                self.assertTrue(attempt['doh'])
                # The core's DNS path is proven before the core is asked about its configuration.
                self.assertEqual(self.kernel.checked, [])

    def test_whole_socks5_replies_are_read_in_the_pieces_they_come_in(self):
        # A reply is a byte stream: the greeting's two bytes, and the CONNECT reply by its address type,
        # may come in pieces. Before 2026-12 the greeting was read by one recv(2): a reply in two
        # pieces failed the handshake (exit 4) though Karing had answered it correctly.
        for label, greeting, connect in (('greeting in two pieces', [b'\x05', b'\x00'], None),
                                         ('IPv6 bound address', b'\x05\x00', b'\x05\x00\x00\x04' + bytes(18)),
                                         ('domain bound address', b'\x05\x00', b'\x05\x00\x00\x03\x09localhost\x01\xbb')):
            with self.subTest(label, path='clean ON: the DoH path'):
                self.reset()
                self.make_off()
                self.kernel.karing_reply = greeting
                if connect:
                    self.kernel.connect_reply = connect
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertTrue(self.kernel.handshakes[0]['doh'])
            if connect:
                continue
            with self.subTest(label, path='repeated ON: the greeting alone'):
                self.reset()
                self.kernel.karing_reply = greeting
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                (attempt,) = self.kernel.handshakes
                self.assertNotIn('doh', attempt)
                self.assertEqual(attempt['greeting'], b'\x05\x01\x00')

    def test_the_cores_configuration_refuses_icmp_to_public_destinations(self):
        # SOCKS5 cannot carry ICMP; without the rule the core's own stack answered an echo to any public
        # address (2026-12-04, on the host: ping 203.0.113.1, 0% loss, 0.3-3 ms) whatever Karing's state.
        rules = self.g['config'](self.state)['route']['rules']
        self.assertEqual(rules[-1], {'network': ['icmp'], 'action': 'reject'})
        # Nothing ahead of it takes ICMP: only DNS is answered by the core.
        self.assertTrue(all(rule['action'] == 'hijack-dns' for rule in rules[:-1]))
        self.assertEqual(self.g['config'](self.state)['route']['final'], 'karing')

    def test_status_asks_the_kernel_where_traffic_goes(self):
        gets = [call for call in self.capture('status') and self.kernel.calls if call[4:6] == ('route', 'get')]
        self.assertEqual(gets, [('ip','-N','-j','-4','route','get','1.1.1.1','uid','65534'),
                                ('ip','-N','-j','-4','route','get','172.21.32.1','uid','65534','ipproto','udp','dport','53'),
                                ('ip','-N','-j','-4','route','get','172.21.32.1','uid','65534','ipproto','tcp','dport','53'),
                                ('ip','-N','-j','-4','route','get','172.21.32.1','uid','65534'),
                                ('ip','-N','-j','-4','route','get','172.21.32.1','uid','999','ipproto','tcp','dport','4066')])
        with self.subTest('a VPN rule ahead of every rule of ours takes the public traffic'):
            self.reset()
            self.add_rules('-4', {'priority': 100, 'src': 'all', 'table': '51820'})
            self.kernel.foreign_route_devices = {'51820': 'wg0'}
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：内核选路不符：UID 65534 到公网 1.1.1.1，实际走 wg0（表 51820），应走 xq-tun（表 20260）；'
                          '可能有其他程序的策略路由或路由排在本功能之前', output)
            # Every rule of ours is in place: only the kernel's own answer shows it.
            self.assertEqual(self.g['route_issues'](self.load_state()), [])
            self.assertEqual(self.mutations(), [])
        with self.subTest('a rule that sends DNS elsewhere'):
            self.reset()
            self.add_rules('-4', {'priority': 200, 'src': 'all', 'iif': 'lo', 'ipproto': 'ipproto-17', 'dport': 53, 'table': '254'})
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：内核选路不符：UID 65534 到 172.21.32.1 的 UDP 53（DNS），实际走 eth0（表 main），'
                          '应走 xq-tun（表 20260）', output)
            self.assertNotIn('TCP 53', output)
        with self.subTest('a lookup that fails is not taken for either answer'):
            self.reset()
            self.kernel.route_get_error = (2, 'RTNETLINK answers: Operation not permitted')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：内核选路无法核实：UID 65534 到公网 1.1.1.1（RTNETLINK answers: Operation not permitted）', output)
        with self.subTest('the core account with UID 65534: another UID is asked'):
            self.reset()
            self.patch_state(uid=65534)
            self.replace_rule('-4', 18401, {'priority': 18401, 'src': 'all', 'uid_start': 65534,
                                            'uid_end': 65534, 'table': '254'})
            self.kernel.calls.clear()
            self.assertEqual(self.g['path_issues'](self.load_state()), [])
            self.assertIn(('ip','-N','-j','-4','route','get','1.1.1.1','uid','65533'), self.kernel.calls)
            self.assertNotIn(('ip','-N','-j','-4','route','get','1.1.1.1','uid','65534'), self.kernel.calls)
        with self.subTest('numeric main table 254 normalized to main'):
            self.reset()
            run = self.g['run']
            self.g['run'] = lambda args, **kw: SimpleNamespace(
                returncode=0, stdout='[{"dst":"172.21.32.1","dev":"eth0","table":"254"}]', stderr='')
            try:
                self.assertEqual(self.g['route_get']('172.21.32.1', 65534), (('eth0', 'main'), None))
            finally:
                self.g['run'] = run
        with self.subTest('not asked while a rule of ours is missing: that is named on its own'):
            self.reset()
            self.drop_rule('-4', 18402)
            self.kernel.calls.clear()
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：IPv4 TUN 路由规则缺失或不匹配', output)
            self.assertFalse([call for call in self.kernel.calls if call[4:6] == ('route', 'get')])
        with self.subTest('Karing outside the private ranges: no direct path to it is expected'):
            self.reset()
            self.kernel.main_routes = [{'dst': 'default', 'gateway': '198.18.0.1', 'dev': 'eth0'},
                                       {'dst': '198.18.0.0/24', 'dev': 'eth0'}]
            self.patch_state(host='198.18.0.1')
            gets = [call[6:] for call in self.capture('status') and self.kernel.calls if call[4:6] == ('route', 'get')]
            self.assertNotIn(('198.18.0.1', 'uid', '65534'), gets)
            self.assertIn(('198.18.0.1', 'uid', '999', 'ipproto', 'tcp', 'dport', '4066'), gets)

    def test_an_nft_listing_that_fails_is_never_taken_for_no_guard(self):
        # Before 2026-12 any failing nft list was taken for \"no table\": status could call a guard gone
        # (or an OFF clean) that it could not see, and OFF went on without deleting it.
        failure = (1, 'netlink: Error: cache initialization failed: Operation not permitted')
        unknown = '无法列出 nft 规则表，无法核实防直连规则：netlink: Error: cache initialization failed: Operation not permitted'
        with self.subTest('ON: neither there nor gone'):
            self.kernel.tables_error = failure
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('防直连：未知（无法列出 nft 规则表）', output)
            self.assertIn('DNS 接管：未知（无法列出 nft 规则表）', output)
            self.assertIn('检查异常：' + unknown, output)
            self.assertNotIn('防直连规则表缺失', output)
            self.assertEqual(self.mutations(), [])
        with self.subTest('OFF: not known to be clean'):
            self.reset()
            self.make_off()
            self.kernel.tables_error = failure
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但无法核实是否还有残留', output)
            self.assertIn('检查异常：' + unknown, output)
        with self.subTest('OFF refuses before its first change'):
            self.reset()
            self.kernel.tables_error = failure
            before = self.world()
            code, out, err = self.run_entry('off')
            self.assertEqual(code, 1)
            self.assertTrue(err.startswith('xq-proxy: ' + unknown + '\n'), err)
            self.assertEqual(self.mutations(), [])
            self.assertEqual(self.world(), before)
        with self.subTest('a listing nft answers with what is not JSON'):
            self.reset()
            self.kernel.tables = lambda: 'table inet xq_proxy'
            with self.assertRaisesRegex(RuntimeError, '^nft -j list tables 的输出无法解析'):
                self.g['guard_loaded']()
        with self.subTest('a table of that name in another family is not the guard'):
            self.reset()
            self.make_off()
            self.kernel.foreign_tables = [('ip', 'xq_proxy'), ('inet', 'filter')]
            self.assertFalse(self.g['guard_loaded']())
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
        with self.subTest('ON: table exists in list tables, but stateless listing fails'):
            self.reset()
            run = self.kernel.run
            def stateless_fails(args, **kw):
                if tuple(args) == ('/usr/sbin/nft', '--stateless', 'list', 'table', 'inet', 'xq_proxy'):
                    raise RuntimeError('/usr/sbin/nft --stateless list table inet xq_proxy：35 秒内没有完成')
                return run(args, **kw)
            self.g['run'] = stateless_fails
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('防直连：未知（无法列出 nft 规则表）', output)
            self.assertIn('检查异常：/usr/sbin/nft --stateless list table inet xq_proxy：35 秒内没有完成', output)
        with self.subTest('clean OFF: transient listing failure in off_residue refuses ON before any change'):
            self.reset()
            self.make_off()
            run = self.kernel.run
            calls = []
            def transient(args, **kw):
                if tuple(args) == ('/usr/sbin/nft', '-j', 'list', 'tables') and not calls:
                    calls.append(1)
                    return SimpleNamespace(returncode=failure[0], stdout='', stderr=failure[1])
                return run(args, **kw)
            self.g['run'] = transient
            self.assert_clean_on_refused(unknown)
        with self.subTest('recovery_hint still reports known rule residue when nft listing fails'):
            self.reset()
            self.enabled.unlink()
            self.kernel.tables_error = failure
            self.assertEqual(self.g['recovery_hint'](), INCOMPLETE_OFF)

    def test_a_rule_listing_that_fails_is_named_not_taken_for_no_rules(self):
        listing = ('ip','-N','-j','-4','rule','show')
        run = self.kernel.run
        def failing(args, **kwargs):
            if tuple(args) == ('/usr/sbin/ip', *listing[1:]):
                self.kernel.calls.append(listing)
                if kwargs.get('check', True):
                    raise RuntimeError('/usr/sbin/ip -N -j -4 rule show: Dump terminated')
                return SimpleNamespace(returncode=2, stdout='', stderr='Dump terminated')
            return run(args, **kwargs)
        self.g['run'] = failing
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn('检查异常：无法列出 -4 策略路由，无法核实本功能的规则：/usr/sbin/ip -N -j -4 rule show: Dump terminated', output)
        self.assertNotIn('缺失或不匹配', output)
        self.g['run'] = run
        self.make_off()
        self.g['run'] = failing
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn('检查异常：无法列出 -4 策略路由：/usr/sbin/ip -N -j -4 rule show: Dump terminated', output)

    def test_a_command_that_does_not_finish_in_time_is_a_failure_named_as_one(self):
        def slow(args, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs['timeout'])
        self.g['subprocess'] = SimpleNamespace(run=slow, TimeoutExpired=subprocess.TimeoutExpired,
                                               SubprocessError=subprocess.SubprocessError)
        with self.assertRaises(RuntimeError) as caught:
            self.original['run']([self.g['NFT'], '-j', 'list', 'tables'])
        self.assertEqual(str(caught.exception), '/usr/sbin/nft -j list tables：35 秒内没有完成')
        with self.assertRaises(RuntimeError) as caught:
            self.original['run']([self.g['SYSTEMCTL'], 'restart', 'xq-proxy.service'], timeout=45)
        self.assertEqual(str(caught.exception), '/usr/bin/systemctl restart xq-proxy.service：45 秒内没有完成')
        # boot-off still resets the switch when systemd does not tell its state in time.
        self.g['run'] = lambda args, **kwargs: slow(args, timeout=35) if args[1:2] == ['show'] else self.kernel.run(args, **kwargs)
        self.assertIsNone(self.g['system_state']())

    def test_repaired_on_has_the_core_judge_the_configuration_before_it_replaces_the_file(self):
        # A repeated ON that writes a new configuration (here: another physical interface) and the core
        # refuses it: before 2026-12 the file was replaced first, so an automatic restart would load it.
        self.kernel.main_routes = [{'dst': 'default', 'gateway': '172.21.32.1', 'dev': 'eth1'},
                                   {'dst': '172.21.32.0/20', 'dev': 'eth1'}]
        self.kernel.devices.add('eth1')
        self.kernel.core_check_error = 'FATAL[0000] decode config at {}: bad\n'
        before = self.config.read_bytes()
        code, out, err = self.run_entry('on')
        self.assertEqual(code, 1)
        self.assertIn('代理核心配置未通过 sing-box check：FATAL[0000] decode config at <待安装的 sing-box.json>: bad', err)
        self.assertEqual(self.config.read_bytes(), before)
        ((path, text),) = self.kernel.checked
        self.assertNotEqual(Path(path), self.config)
        self.assertIn('"bind_interface": "eth1"', text)
        self.assertNotIn(RESTART, self.kernel.calls)

    def test_prepare_starts_no_core_on_a_configuration_this_controller_did_not_generate(self):
        extra = json.loads(self.config.read_text())
        extra['outbounds'].append({'type': 'direct', 'tag': 'direct'})
        wanted = json.dumps(self.g['config'](self.state), indent=2)
        repeated = wanted.replace('\n  "route": ', '\n  "route": {"auto_detect_interface": true},\n  "route": ', 1)
        self.assertEqual(json.loads(repeated), json.loads(wanted))     # what Python alone would take for it
        cases = (('another outbound beside Karing\'s', json.dumps(extra, indent=2) + '\n'),
                 ('not JSON', '{"outbounds": ['),
                 # 2026-12-09 (revision D, item 23): sing-box merges the two, Python keeps the last.
                 ('a repeated key, the last of them as generated', repeated + '\n'),
                 ('for another gateway', json.dumps(self.g['config'](dict(self.state, host='172.21.32.9')), indent=2) + '\n'))
        for label, text in cases:
            with self.subTest(label):
                self.reset()
                self.config.write_text(text)
                record = self.record.read_bytes()
                with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.new_start()}), \
                        self.assertRaisesRegex(RuntimeError, '不是控制器按状态记录生成的配置（被改动或写坏）；拒绝启动核心'):
                    self.original['prepare']()
                self.assertEqual(self.record.read_bytes(), record)
        with self.subTest('a state record that cannot be read'):
            self.reset()
            self.statefile.write_text('{"uid": ')
            with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.new_start()}), \
                    self.assertRaisesRegex(RuntimeError, '^无法按状态记录生成预期的代理核心配置（UnreadableState: 状态记录 '):
                self.original['prepare']()
        with self.subTest('what it generates: recorded by the digest of the bytes it read'):
            self.reset()
            initial = self.config.read_bytes()
            loads = json.loads
            def mutate_after_read(data, **options):
                parsed = loads(data, **options)
                # Mutate the file on disk after prepare() read it once: prepare() must hash the bytes it read.
                self.config.write_bytes(initial + b'\n')
                return parsed
            with mock.patch.dict(self.g, {'json': SimpleNamespace(loads=mutate_after_read, dumps=json.dumps)}), \
                    mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.new_start()}):
                self.original['prepare']()
            record = self.read_record()
            self.assertEqual((record['config_digest'], record['loaded']), (sha256(initial), False))
        with self.subTest('systemd restarts the core onto an altered file: no core, no routes'):
            self.reset()
            self.config.write_text(cases[0][1])
            self.kernel.restart()
            self.assertFalse(self.kernel.core)

    def test_a_core_account_made_again_leaves_no_rule_behind_whatever_step_fails(self):
        # The account xq-proxy now has UID 1001; rule 18401 of the core still names 999. Before 2026-12
        # the record took 1001 before the rule was replaced: an ON that failed in between left 999's rule
        # to nobody, OFF kept it and every later ON refused over it.
        old = {'priority': 18401, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': '254'}
        def failed_on():
            self.reset()
            self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1001))
            # The old account's core has gone (with a running one, its sockets of UID 999 on the entry
            # keep any ON from going on); the next core runs as 1001.
            self.kernel.core = self.kernel.link_up = False
            self.kernel.listener_uid = 1001
            self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
            code, out, err = self.run_entry('on')
            self.assertEqual(code, 1)
            state = self.load_state()
            self.assertEqual((state['uid'], state['replaced_uids']), (1001, [999]))
            self.assertIn(old, self.kernel.rules4)
            self.kernel.karing_connect_error = None
        with self.subTest('status names the rule as not the one wanted'):
            failed_on()
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：代理用户路由规则缺失或不匹配', output)
        with self.subTest('OFF deletes it as this feature\'s'):
            failed_on()
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertFalse([rule for rule in self.kernel.rules4 if rule['priority'] in RESERVED4])
            self.assertNotIn('replaced_uids', self.load_state())
        with self.subTest('the next ON replaces it'):
            failed_on()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            (rule,) = [rule for rule in self.kernel.rules4 if rule['priority'] == 18401]
            self.assertEqual((rule['uid_start'], rule['uid_end']), (1001, 1001))
            self.assertNotIn('replaced_uids', self.load_state())
        with self.subTest('two UID changes when the first ON stopped after replacing 18401 before save'):
            for recover in ('off', 'on'):
                self.reset()
                self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1001))
                self.kernel.core = self.kernel.link_up = False
                self.kernel.listener_uid = 1001
                # ON #1 replaces 999 with 1001 in the kernel, then gets cut short before save(s) pops replaced_uids.
                self.kernel.after_call = lambda args, _: (
                    setattr(self.kernel, 'after_call', None) or (_ for _ in ()).throw(Interrupted('18401'))
                    if args == ('ip', '-4', 'rule', 'add', 'pref', '18401', 'uidrange', '1001-1001', 'lookup', 'main') else None)
                with self.assertRaises(Interrupted):
                    self.capture('on')
                self.assertEqual(self.load_state()['replaced_uids'], [999])
                self.assertIn({'priority': 18401, 'src': 'all', 'uid_start': 1001, 'uid_end': 1001, 'table': '254'},
                              self.kernel.rules4)
                # Account recreated a second time as 1002; ON #2 fails at preflight after saving state.
                self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1002))
                self.kernel.listener_uid = 1002
                self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
                self.assertEqual(self.run_entry('on')[0], 1)
                self.assertEqual(self.load_state()['replaced_uids'], [999, 1001])
                self.kernel.karing_connect_error = None
                result, output = self.capture(recover)
                self.assertEqual(result, 0, output)
                self.assertNotIn('replaced_uids', self.load_state())
                if recover == 'off':
                    self.assertFalse([rule for rule in self.kernel.rules4 if rule['priority'] in RESERVED4])
                else:
                    (rule,) = [rule for rule in self.kernel.rules4 if rule['priority'] == 18401]
                    self.assertEqual((rule['uid_start'], rule['uid_end']), (1002, 1002))

    def test_clean_on_refuses_a_device_of_the_tuns_name(self):
        self.make_off()
        self.kernel.foreign_links = ['xq-tun']
        self.assert_clean_on_refused('已有名为 xq-tun 的网络接口，而代理核心没有运行：它不是本功能的；拒绝启用。'
                                     '请先查明是哪个程序创建了它（ip -d link show xq-tun）',
                                     status_issue='已有名为 xq-tun 的网络接口，而代理核心没有运行：它不是本功能的；'
                                                  'xq_proxyon 会因此拒绝启用。请先查明是哪个程序创建了它（ip -d link show xq-tun）')
        self.assertEqual(self.kernel.handshakes, [])
        # Empty stdout from ip -j link show is an error, never taken for no links.
        self.kernel.foreign_links = []
        run = self.kernel.run
        self.g['run'] = lambda args, **kw: (SimpleNamespace(returncode=0, stdout='', stderr='')
                                            if tuple(args) == ('/usr/sbin/ip', '-j', 'link', 'show') else run(args, **kw))
        code, out, err = self.run_entry('on')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('未改变网络', err)

    def test_the_core_unit_restarts_the_core_whatever_ends_it_backing_off(self):
        unit = Path(__file__).with_name('xq-proxy.service').read_text()
        lines = [line for line in unit.splitlines() if line and not line.startswith('#')]
        for wanted in ('Restart=always', 'RestartSec=2', 'RestartSteps=5', 'RestartMaxDelaySec=60',
                       'StartLimitIntervalSec=0', 'ConditionPathExists=/var/lib/xq-proxy/enabled'):
            self.assertEqual(lines.count(wanted), 1, wanted)
        self.assertFalse([line for line in lines if line.startswith(('StartLimitBurst=', 'Restart=on-'))])
        # OFF removes the marker before it stops the core: a restart after it is skipped by the condition.
        calls = []
        self.kernel.on_stop = lambda: calls.append(self.enabled.exists())
        result, output = self.capture('off')
        self.assertEqual((result, calls), (0, [False]), output)

    def test_a_state_record_that_cannot_be_read(self):
        for broken in ('{"uid": 999,', '[1, 2]', ''):
            with self.subTest(broken=broken, action='ON and status refuse, naming it'):
                self.reset()
                self.statefile.write_text(broken)
                for action in ('on', 'status'):
                    before = self.world()
                    code, out, err = self.run_entry(action)
                    self.assertEqual(code, 1)
                    self.assertTrue(err.startswith(f'xq-proxy: 状态记录 {self.statefile} 无法读取（'), err)
                    self.assertIn('请执行 xq_proxyoff', err)
                    self.assertEqual(self.world(), before)
            for from_boot in (False, True):
                with self.subTest(broken=broken, action='boot-off' if from_boot else 'off'):
                    self.reset()
                    for kept in self.state_dir.glob('state.json.unreadable-*'):
                        kept.unlink()
                    self.statefile.write_text(broken)
                    self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        result, output = self.capture('off', from_boot=from_boot)
                    self.assertEqual(result, 0, output)
                    (kept,) = self.state_dir.glob('state.json.unreadable-*')
                    self.assertEqual(kept.read_text(), broken)
                    self.assertIn(f'已改名为 {kept}', err.getvalue())
                    # Every rule, route, DNS mapping and the guard of this feature went.
                    self.assertEqual(self.kernel.zone_entries, [])
                    self.assertNotIn(ZONE_AFTER_OFF, output)
                    self.assertFalse([rule for rule in self.kernel.rules4 if rule['priority'] in RESERVED4])
                    self.assertFalse([rule for rule in self.kernel.rules6 if rule['priority'] in RESERVED6])
                    self.assertEqual((self.kernel.routes4, self.kernel.routes6, self.kernel.guard), ([], [], False))
                    self.assertEqual(self.load_state()['phase'], 'off')
                    self.assertIn('代理状态：已关闭（恢复原网络）', output)
        with self.subTest('a dangling symlink at state.json is also unreadable, not absent'):
            self.reset()
            self.statefile.unlink()
            self.statefile.symlink_to(self.state_dir / 'nowhere')
            self.assertEqual(self.run_entry('status')[0], 1)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.capture('off')[0], 0)
            self.assertEqual(self.load_state()['phase'], 'off')

    def test_a_state_record_without_a_field_says_so(self):
        state = self.load_state()
        del state['uid']
        self.save(state)
        self.kernel.guard = False
        code, out, err = self.run_entry('on')
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith(f"xq-proxy: 状态记录 {self.statefile} 缺少字段 'uid'（可能损坏或来自很旧的版本）；"
                                       '请执行 xq_proxyoff 清理后再执行 xq_proxyon\n'), err)

    def deployment_tree(self):
        """Files and directories as status checks them, below a root of their own (DEPLOY_ROOT)."""
        top = self.root/'deploy'
        shutil.rmtree(top, ignore_errors=True)
        (top/'usr'/'bin').mkdir(parents=True)
        (top/'etc'/'xq-proxy').mkdir(parents=True)
        (top/'var'/'lib'/'xq').mkdir(parents=True)
        (top/'usr'/'bin'/'sing-box').write_text('core\n')
        (top/'etc'/'xq-proxy'/'sing-box.json').write_text('{}\n')
        for path in (top, top/'usr', top/'usr'/'bin', top/'etc', top/'etc'/'xq-proxy',
                     top/'var', top/'var'/'lib', top/'var'/'lib'/'xq'):
            path.chmod(0o755)
        (top/'usr'/'bin'/'sing-box').chmod(0o755)
        (top/'etc'/'xq-proxy'/'sing-box.json').chmod(0o644)
        self.g.update(DEPLOYED=(top/'usr'/'bin'/'sing-box', top/'etc'/'xq-proxy',
                                top/'etc'/'xq-proxy'/'sing-box.json', top/'var'/'lib'/'xq'),
                      OPTIONAL_DEPLOYED=frozenset({top/'etc'/'xq-proxy'/'sing-box.json'}),
                      DEPLOY_ROOT=top)
        return top

    def test_status_names_installed_files_others_could_change(self):
        with self.subTest('root\'s alone, with or without optional config file: nothing to name'):
            top = self.deployment_tree()
            self.assertEqual(self.g['deployment_issues'](), [])
            (top/'etc'/'xq-proxy'/'sing-box.json').unlink()
            self.assertEqual(self.g['deployment_issues'](), [])
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
        cases = (('world-writable only (0o646)', lambda top: (top/'usr'/'bin'/'sing-box').chmod(0o757),
                  '非 root 用户可以改写部署文件或其上级目录：{top}/usr/bin/sing-box'),
                 ('group-writable only (0o664) with non-root gid',
                  lambda top: (top/'etc'/'xq-proxy'/'sing-box.json').chmod(0o664),
                  '非 root 用户可以改写部署文件或其上级目录：{top}/etc/xq-proxy/sing-box.json'),
                 ('a directory above one', lambda top: (top/'usr').chmod(0o757),
                  '非 root 用户可以改写部署文件或其上级目录：{top}/usr'),
                 ('a dangling link in place of a parent directory stops at the link',
                  lambda top: (shutil.rmtree(top/'usr'/'bin'), (top/'usr'/'bin').symlink_to(top/'nowhere')),
                  '部署文件或其上级目录是符号链接：{top}/usr/bin'),
                 ('a link in place of a directory', lambda top: (shutil.rmtree(top/'var'/'lib'/'xq'),
                                                                 (top/'var'/'lib'/'xq').symlink_to(top/'usr')),
                  '部署文件或其上级目录是符号链接：{top}/var/lib/xq'),
                 ('one that is gone', lambda top: (top/'usr'/'bin'/'sing-box').unlink(),
                  '无法检查部署文件：{top}/usr/bin/sing-box（No such file or directory）'),
                 ('another owner', lambda top: self.g.update(LOCK_OWNER=os.getuid() + 1),
                  '非 root 用户可以改写部署文件或其上级目录：{top}、{top}/usr、{top}/usr/bin、{top}/usr/bin/sing-box'))
        for label, change, issue in cases:
            with self.subTest(label):
                self.reset()
                top = self.deployment_tree()
                change(top)
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('检查异常：' + issue.format(top=top), output)
                self.g['LOCK_OWNER'] = os.getuid()

    def test_status_local_reads_this_host_alone_and_fingerprint_names_the_files(self):
        result, output = self.capture('status', local_only=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.probes, [])
        self.assertIn('默认 DNS 连通性：未探测（--local 只检查本机）', output)
        self.g['os'] = Euid(0)
        self.g['locked'] = contextlib.nullcontext
        code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status', '--local'])
        self.assertEqual((code, err, self.probes), (0, '', []), out)
        # Single space-containing argument is rejected, not split into two.
        for bad_argv in (['xq-proxyctl', 'status', '--probe'], ['xq-proxyctl', 'status --local']):
            code, out, err = self.run_entry(None, argv=bad_argv)
            self.assertEqual((code, out), (1, ''))
            self.assertTrue(err.startswith('xq-proxy: ' + USAGE + '\n'), err)
        units = self.root/'units'
        units.mkdir()
        (units/'xq-proxy.service').write_text('[Unit]\n')
        (units/'xq-proxy-boot.service').write_text('[Unit]\n')
        self.kernel.boot_unit['FragmentPath'] = str(units/'xq-proxy-boot.service')
        self.g.update(INSTALLED=str(CONTROLLER), UNIT_DIR=units)
        expected = [
            sha256(CONTROLLER.read_bytes())[:12] + f'  {CONTROLLER}',
            sha256(b'[Unit]\n')[:12] + f'  {units}/xq-proxy.service',
            f'missing  {units}/xq-proxy-boot.service',
            sha256(self.core_binary.read_bytes())[:12] + f'  {self.core_binary}',
            sha256(self.config.read_bytes())[:12] + f'  {self.config}']
        (units/'xq-proxy-boot.service').unlink()
        for argv in (['xq-proxyctl', 'fingerprint'], ['xq-proxyctl', 'status', '--fingerprint']):
            code, out, err = self.run_entry(None, argv=argv)
            self.assertEqual((code, err), (0, ''))
            self.assertEqual(out.splitlines(), expected)

    # ---- 2026-12-09 (revision C, item 13): OFF over a record set aside stops the DNS rewrite first
    def zone_mapping(self, sport):
        """A UDP query to WSL's resolver translated to the entry, as conntrack lists it (zone and DNS mark)."""
        return ZONE_ENTRY.format(mark=DNS_MARK).replace('sport=40000', f'sport={sport}').replace(
            'dport=40000', f'dport={sport}')

    def dns_keeps_coming(self):
        """Applications whose DNS keeps going out: one new query per conntrack delete round, which
        becomes a mapping exactly while the loaded guard has its rewrite chain (dns_nat_output)."""
        self.ports = iter(range(41000, 60000))
        self.created = []

        def after(call, data):
            if call == (str(self.conntrack), *CONNTRACK_DELETE) and self.kernel.guard \
                    and 'dns_nat_output' in chains(self.kernel.table):
                entry = self.zone_mapping(next(self.ports))
                self.kernel.zone_entries.append(entry)
                self.created.append(entry)
        self.kernel.after_call = after

    def corrupt(self, text='{"uid": 999,'):
        for old in self.state_dir.glob('state.json.unreadable-*'):
            old.unlink()
        self.statefile.write_text(text)

    def assert_clean_off(self, output, label=''):
        self.assertIn('代理状态：已关闭（恢复原网络）', output, label)
        self.assertEqual(self.kernel.zone_entries, [], label)
        self.assertFalse([rule for rule in self.kernel.rules4 if rule['priority'] in RESERVED4], label)
        self.assertFalse([rule for rule in self.kernel.rules6 if rule['priority'] in RESERVED6], label)
        self.assertEqual((self.kernel.routes4, self.kernel.routes6, self.kernel.guard, self.kernel.core),
                         ([], [], False, False), label)
        self.assertFalse(self.enabled.exists() or self.runtime.exists(), label)
        state = self.load_state()
        self.assertEqual((state['phase'], state.get('unreadable_recovery')), ('off', None), label)
        # The core UID taken for the guard is the guard's alone: never recorded (owned_rule by shape).
        self.assertNotIn('uid', state, label)

    # ---- upgrade.py's view of the same machine
    def upgrade_view(self):
        """upgrade.py's off_residue() (what --check and --install refuse over) on the fake machine: its
        files copied below a root of its own, its commands answered by the same fake kernel."""
        U = upgrade_module()
        root = Path(tempfile.mkdtemp(prefix='xq-upgrade-view-'))
        self.addCleanup(shutil.rmtree, root, True)
        state = root / 'var' / 'lib' / 'xq-proxy'
        state.mkdir(parents=True)
        for directory, mode in ((root, 0o755), (root / 'var', 0o755), (root / 'var' / 'lib', 0o755), (state, 0o700)):
            directory.chmod(mode)
        for directory in (root / 'run', root / 'etc'):
            directory.mkdir()
            directory.chmod(0o755)
        for path in self.state_dir.iterdir():
            if path.is_file() and not path.is_symlink():
                copied = state / path.name
                shutil.copyfile(path, copied)
                copied.chmod(0o600)
        if os.path.lexists(self.statefile) and not (self.statefile.is_file() and not self.statefile.is_symlink()):
            (state / 'state.json').write_text('not a regular file in the controller sandbox')
            (state / 'state.json').chmod(0o600)
        if self.runtime.exists():
            (root / 'run' / 'xq-proxy-enabled').write_text('on\n')
        if self.resolv.exists():
            (root / 'etc' / 'resolv.conf').write_bytes(self.resolv.read_bytes())
        kernel = self.kernel

        def answer(args, data=None, timeout=60):
            def ask(*command):
                r = kernel.run(list(command), check=False)
                return SimpleNamespace(returncode=r.returncode, stdout=r.stdout, stderr=r.stderr)
            if args[:3] == ['systemctl', 'show', U.SERVICE]:
                active, sub = kernel.core_active_state or (('active', 'running') if kernel.core else ('inactive', 'dead'))
                values = dict(LoadState='loaded', ActiveState=active, SubState=sub, UnitFileState='disabled',
                              FragmentPath=str(U.UNIT_DIR / U.SERVICE), DropInPaths='', NeedDaemonReload='no',
                              MainPID=kernel.main_pid if active == 'active' else '0')
                return SimpleNamespace(returncode=0, stdout=''.join(f'{k}={v}\n' for k, v in values.items()), stderr='')
            if args[:3] == ['systemctl', 'show', U.BOOT]:
                values = dict(LoadState='loaded', ActiveState='active', SubState='exited', UnitFileState='enabled',
                              FragmentPath=str(U.UNIT_DIR / U.BOOT), DropInPaths='', NeedDaemonReload='no', MainPID='0')
                return SimpleNamespace(returncode=0, stdout=''.join(f'{k}={v}\n' for k, v in values.items()), stderr='')
            if args == ['nft', '-j', 'list', 'tables']:
                return ask('/usr/sbin/nft', '-j', 'list', 'tables')
            if len(args) == 5 and args[:2] == ['ip', '-j'] and args[3:] == ['rule', 'show']:
                # ip -j without -N: the controller's fake lists the -N form, which own_rule() takes as well.
                return SimpleNamespace(returncode=0, stdout=json.dumps(kernel.listed_rules(args[2])), stderr='')
            if len(args) == 8 and args[:3] == ['ip', '-N', '-j'] and args[4:] == ['route', 'show', 'table', 'all']:
                return ask('/usr/sbin/ip', *args[1:])
            if args == ['ip', '-j', 'link', 'show']:
                return ask('/usr/sbin/ip', '-j', 'link', 'show')
            if args == [U.CONNTRACK, '-L', '-f', 'ipv4', '--zone', str(U.DNS_ZONE)]:
                return ask(str(self.conntrack), '-L', '-f', 'ipv4', '--zone', '20262')
            raise AssertionError('upgrade.py asked the fake machine something unexpected: ' + repr(args))

        system = U.System(root, runner=answer)
        system.families = lambda: ('-4',) if kernel.no_ipv6 else ('-4', '-6')
        return U.off_residue(system)

    # ---- the regressions
    def test_off_over_a_set_aside_record_stops_translating_before_it_deletes_mappings(self):
        for from_boot in (False, True):
            for retry in (False, True):
                label = f"{'boot-off' if from_boot else 'off'}{', over the recovery record' if retry else ''}"
                with self.subTest(label):
                    self.reset()
                    self.corrupt()
                    if retry:
                        # The first OFF stopped where it began (nft could not list the tables): the record
                        # set aside, the recovery record in its place, nothing else changed.
                        self.kernel.tables_error = (1, 'Error: Could not process rule: Operation not permitted')
                        with contextlib.redirect_stderr(io.StringIO()):
                            self.assertEqual(self.run_entry('off')[0], 1)
                        self.kernel.tables_error = None
                        self.assertTrue(self.load_state()['unreadable_recovery'])
                        self.kernel.calls.clear()
                    self.kernel.zone_entries = [self.zone_mapping(40000)]
                    self.dns_keeps_coming()
                    with contextlib.redirect_stderr(io.StringIO()):
                        result, output = self.capture('off', from_boot=from_boot)
                    self.assertEqual(result, 0, output)
                    # No mapping was made after the first delete: the rewrite chain had gone before it.
                    self.assertEqual(self.created, [])
                    calls = self.kernel.calls
                    load, stop = calls.index(('nft', '-f', '-')), calls.index(('systemctl', 'stop', 'xq-proxy.service'))
                    first_delete = calls.index((str(self.conntrack), *CONNTRACK_DELETE))
                    self.assertLess(load, stop)
                    self.assertLess(stop, first_delete)
                    # The stop form, for the core account's UID as ON takes it (the harness's getpwnam: 999).
                    loaded = chains(self.kernel.loads[-1])
                    self.assertNotIn('dns_nat_output', loaded)
                    self.assertIn('meta skuid != 999 meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
                                  'counter reject with icmpx type admin-prohibited', loaded['dns_zone_output'])
                    self.assert_clean_off(output, label)
                    (kept,) = self.state_dir.glob('state.json.unreadable-*')
                    self.assertEqual(kept.read_text(), '{"uid": 999,')
                    self.assertIn((syslog.LOG_WARNING, 'off over a state record set aside: shutdown-stage guard loaded '
                                   'for the xq-proxy account (uid 999, not recorded)'), self.syslog.records)

    def test_off_over_a_set_aside_record_without_the_core_account_or_a_gateway(self):
        def no_account():
            def missing(name):
                raise KeyError(f'getpwnam(): name not found: {name!r}')
            self.g['pwd'] = SimpleNamespace(getpwnam=missing)
        def no_gateway():
            # No default route while the record is set aside: it names no host or interface.
            self.kernel.main_routes = [{'dst': '172.21.32.0/20', 'dev': 'eth0'}]
        for label, arrange in (('no core account', no_account), ('no gateway on record', no_gateway)):
            with self.subTest(label):
                self.reset()
                self.corrupt()
                arrange()
                self.kernel.zone_entries = [self.zone_mapping(40000)]
                self.dns_keeps_coming()
                with contextlib.redirect_stderr(io.StringIO()):
                    result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.created, [])
                calls = self.kernel.calls
                # The rewrite chain goes before the core stops, nothing else of the guard is changed
                # (no load), and the guard as a whole goes last as always.
                self.assertNotIn(('nft', '-f', '-'), calls)
                self.assertLess(calls.index(DELETE_DNS_NAT), calls.index(('systemctl', 'stop', 'xq-proxy.service')))
                self.assertLess(calls.index(DELETE_DNS_NAT), calls.index((str(self.conntrack), *CONNTRACK_DELETE)))
                self.assertEqual(calls.count(DELETE_DNS_NAT), 1)
                self.assert_clean_off(output, label)
                why = 'no xq-proxy account' if label == 'no core account' else 'no gateway on record'
                self.assertIn((syslog.LOG_WARNING, f'off over a state record set aside ({why}): DNS rewrite chain '
                               'dns_nat_output removed, the rest of the loaded guard kept'), self.syslog.records)

    def test_a_rewrite_chain_still_listed_after_its_deletion_stops_the_off(self):
        """The deletion is shown by listing again: a chain still loaded after nft returned 0 would keep making
        mappings, so OFF stops there with the guard kept, and the next OFF finishes."""
        self.corrupt()
        self.g['pwd'] = SimpleNamespace(getpwnam=lambda name: (_ for _ in ()).throw(KeyError(name)))
        kept_table = []

        def back(call, data):
            if call == DELETE_DNS_NAT and not kept_table:
                kept_table.append(self.kernel.table)
        def restore(call, data):
            if call == DELETE_DNS_NAT and len(kept_table) == 1:
                self.kernel.table = kept_table.pop()
                kept_table.append(None)
        self.kernel.on_call, self.kernel.after_call = back, restore
        with contextlib.redirect_stderr(io.StringIO()):
            code, out, err = self.run_entry('off')
        self.assertEqual(code, 1, out + err)
        self.assertIn('无法删除 DNS 改写链 dns_nat_output，DNS 映射会不断产生；guard 保留', err)
        self.assertTrue(self.kernel.guard)
        self.assertNotIn((str(self.conntrack), *CONNTRACK_DELETE), self.kernel.calls)
        self.kernel.on_call = self.kernel.after_call = None
        with contextlib.redirect_stderr(io.StringIO()):
            result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assert_clean_off(output)

    def test_a_converged_off_from_a_set_aside_record_is_a_clean_off_for_the_upgrade(self):
        """修好后能继续升级: what upgrade.py --check and --install refuse over (off_residue), read from the
        same machine. Before: the record that cannot be read and everything ON left. After OFF: nothing."""
        U = upgrade_module()
        self.corrupt()
        self.kernel.zone_entries = [self.zone_mapping(40000)]
        on, issues = self.upgrade_view()
        self.assertTrue(on)
        self.assertIn(f'{U.STATEFILE} 不是有效的 JSON', issues)
        self.dns_keeps_coming()
        with contextlib.redirect_stderr(io.StringIO()):
            code, out, err = self.run_entry('off')
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.upgrade_view(), (False, []))
        # And the controller agrees: status is 0, and a first ON starts from here.
        self.assertEqual(self.capture('status')[0], 0)
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_the_core_uid_taken_for_the_guard_is_never_recorded(self):
        """The rule at 18401 of a core UID that has since changed (the account made again) is this
        feature's by its shape while the record names no UID: OFF deletes it, so neither upgrade.py
        (any rule at 18400-18402 is residue) nor the next ON (a reserved priority in use) stops at it."""
        self.replace_rule('-4', 18401, {'priority': 18401, 'src': 'all', 'uid_start': 998, 'uid_end': 998,
                                        'table': '254'})
        self.corrupt()
        self.kernel.zone_entries = [self.zone_mapping(40000)]
        self.dns_keeps_coming()
        with contextlib.redirect_stderr(io.StringIO()):
            code, out, err = self.run_entry('off')
        self.assertEqual(code, 0, out + err)
        self.assertFalse([rule for rule in self.kernel.rules4 if rule['priority'] == 18401])
        self.assertNotIn('uid', self.load_state())
        self.assertEqual(self.upgrade_view(), (False, []))
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_a_stop_between_setting_aside_and_the_recovery_record_keeps_the_record(self):
        """Item 20 (2026-12-07): state.json that is not a regular file is renamed, not linked; an OFF
        stopped (Ctrl-C, SIGTERM) after the rename and before the recovery record takes its place
        still leaves the recovery record, so the next OFF knows the zone, mark and entry it owns."""
        class StopAtReplace(Euid):
            def replace(inner, source, target):
                if Path(target) == self.statefile and '-recovery-' in Path(source).name and not stopped:
                    stopped.append(source)
                    raise KeyboardInterrupt
                return os.replace(source, target)
        for label, corrupt in (('directory', lambda: self.statefile.mkdir()),
                               ('dangling symlink', lambda: self.statefile.symlink_to(self.state_dir / 'nowhere'))):
            with self.subTest(label):
                self.reset()
                self.statefile.unlink()
                corrupt()
                stopped = []
                self.g['os'] = StopAtReplace(os.geteuid())
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                    self.g['set_aside_state'](ValueError('state.json 不是有效的 JSON'))
                self.g['os'] = os
                self.assertEqual(len(stopped), 1)
                self.assertTrue(self.statefile.is_file() and not self.statefile.is_symlink())
                record = self.load_state()
                self.assertEqual((record['phase'], record['unreadable_recovery'], record['dns_zone'], record['dns_mark']),
                                 ('disabling', True, 20262, DNS_MARK))
                self.assertEqual(len(list(self.state_dir.glob('state.json.unreadable-*'))), 1)
                self.assertEqual(list(self.state_dir.glob('.state.json-recovery-*')), [])
                with contextlib.redirect_stderr(io.StringIO()):
                    result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.load_state()['phase'], 'off')
                for old in self.state_dir.glob('state.json.unreadable-*'):
                    shutil.rmtree(old) if old.is_dir() and not old.is_symlink() else old.unlink()
        with self.subTest('stopped before the rename: state.json as it was, no temporary file left'):
            class StopAtRename(Euid):
                def rename(inner, source, target):
                    raise KeyboardInterrupt
            self.reset()
            self.statefile.unlink()
            self.statefile.mkdir()
            self.g['os'] = StopAtRename(os.geteuid())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                self.g['set_aside_state'](ValueError('state.json 不是有效的 JSON'))
            self.g['os'] = os
            self.assertTrue(self.statefile.is_dir())
            self.assertEqual(list(self.state_dir.glob('state.json.unreadable-*')), [])
            self.assertEqual(list(self.state_dir.glob('.state.json-recovery-*')), [])
            self.statefile.rmdir()

    def test_unreadable_state_recovery_is_retryable_across_every_off_interruption(self):
        # Reproduces the Revision A gap: corrupt state.json + transient failure during 1st OFF must keep
        # recovery credentials on disk so 2nd OFF cleans both DNS_MARK mappings and unmarked own leftovers
        # while preserving foreign flows, and in-between status/on/prepare never crash or misattribute port 40.
        for label, setup_corrupt in (
                ('truncated json', lambda: self.statefile.write_text('{"uid": 999,')),
                ('dangling symlink', lambda: (self.statefile.unlink(),
                                              self.statefile.symlink_to(self.state_dir/'missing-target'))),
                ('symlink to file', lambda: (self.statefile.unlink(),
                                             (self.state_dir/'other').write_text('not-json'),
                                             self.statefile.symlink_to(self.state_dir/'other'))),
                ('directory', lambda: (self.statefile.unlink(), self.statefile.mkdir()))):
            with self.subTest(kind=label, scenario='nft failure on 1st OFF then retry OFF then clean ON'):
                self.reset()
                for old in self.state_dir.glob('state.json.unreadable-*'):
                    if old.is_dir() and not old.is_symlink():
                        shutil.rmtree(old)
                    else:
                        old.unlink()
                setup_corrupt()
                self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK), SOCKETLESS_FROM_ENTRY, FOREIGN_FLOW]
                self.kernel.tables_error = (1, 'Error: Could not process rule: Operation not permitted')
                code, out, err = self.run_entry('off')
                self.assertEqual(code, 1)
                self.assertTrue(self.statefile.is_file() and not self.statefile.is_symlink())
                recovered = self.load_state()
                self.assertEqual((recovered['dns_zone'], recovered['dns_mark'], recovered['phase']),
                                 (20262, DNS_MARK, 'disabling'))
                self.kernel.tables_error = None
                # While recovery is unfinished: status reports incomplete OFF (never RESTARTED or foreign MainPID),
                # prepare refuses to start core, ON refuses before changing anything, and recovery_hint when guard
                # is absent recommends only off (never on).
                self.kernel.guard, self.kernel.table = False, ''
                self.assertIn('off', self.g['recovery_hint']())
                self.assertNotIn('sudo xq-proxyctl on', self.g['recovery_hint']())
                self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state)
                s_code, s_out = self.capture('status')
                self.assertEqual(s_code, 1, s_out)
                self.assertNotIn(RESTARTED, s_out)
                self.assertNotIn(ENTRY_TAKEN, s_out)
                self.assertIn('xq_proxyoff', s_out)
                with mock.patch.dict(os.environ, {'INVOCATION_ID': self.kernel.new_start()}), \
                        self.assertRaisesRegex(RuntimeError, '关闭尚未完成|损坏'):
                    self.original['prepare']()
                on_code, _, on_err = self.run_entry('on')
                self.assertEqual(on_code, 1)
                self.assertIn('xq_proxyoff', on_err)
                self.assertNotIn("缺少字段 'uid'", on_err)
                # 2nd OFF cleans own mapping + unmarked leftover, preserves FOREIGN_FLOW, exits 0 with warning.
                code2, out2 = self.capture('off')
                self.assertEqual(code2, 0, out2)
                self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
                self.assertIn(ZONE_AFTER_OFF, out2)
                self.assertEqual(self.load_state()['phase'], 'off')
                # Once FOREIGN_FLOW expires, clean ON runs DOH_PROBE and succeeds, even if core UID changed.
                self.kernel.zone_entries = []
                self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1001))
                self.kernel.listener_uid = 1001
                code_on, out_on = self.capture('on')
                self.assertEqual(code_on, 0, out_on)
                self.assertTrue(self.kernel.handshakes and self.kernel.handshakes[-1].get('doh'))
        with self.subTest('every step of OFF after set_aside_state refuses mid-way ON and converges on 2nd OFF'):
            self.reset()
            self.statefile.write_text('corrupt')
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.capture('off')[0], 0)
            total = len(self.kernel.calls)
            for idx in range(total):
                self.reset()
                for old in self.state_dir.glob('state.json.unreadable-*'):
                    if old.is_dir() and not old.is_symlink():
                        shutil.rmtree(old)
                    else:
                        old.unlink()
                self.statefile.write_text('corrupt')
                self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK), BLOCK_ONLY_LEFTOVER]
                seen = []
                def stop_at(args, data, limit=idx + 1):
                    seen.append(args)
                    if len(seen) == limit:
                        self.kernel.on_call = None
                        raise RuntimeError(' '.join(args) + ': simulated failure')
                self.kernel.on_call = stop_at
                with contextlib.redirect_stderr(io.StringIO()):
                    self.run_entry('off')
                self.kernel.on_call = None
                if self.load_state().get('phase') != 'off':
                    # Mid-recovery ON must refuse without mutating or turning ON; status must return 1.
                    self.assertEqual(self.capture('status')[0], 1, f'status at step {idx}: {seen[-1]}')
                    self.assertEqual(self.run_entry('on')[0], 1, f'on at step {idx}: {seen[-1]}')
                # 2nd OFF must finish cleaning everything, and subsequent clean ON must succeed.
                self.assertEqual(self.capture('off')[0], 0, f'2nd off at step {idx}: {seen[-1]}')
                self.assertEqual(self.kernel.zone_entries, [], f'zone at step {idx}: {seen[-1]}')
                self.assertEqual(self.capture('on')[0], 0, f'clean on after step {idx}: {seen[-1]}')

    def test_systemd_query_failures_and_transitional_states_never_pass_for_clean_off(self):
        bus_err = (1, 'Failed to connect to bus: Host is down')
        with self.subTest('OFF: bus error yields unverified OFF, never clean OFF, and refuses clean ON'):
            self.make_off()
            self.kernel.core_state_error = bus_err
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但无法核实是否还有残留', output)
            self.assertIn('无法查询 xq-proxy.service 状态：Failed to connect to bus: Host is down', output)
            self.kernel.core_state_error = None
            run = self.kernel.run
            calls = []
            def transient_bus(args, **kw):
                if tuple(args) == ('/usr/bin/systemctl', *CORE_STATE_SHOW[1:]) and not calls:
                    calls.append(1)
                    return SimpleNamespace(returncode=bus_err[0], stdout='', stderr=bus_err[1])
                return run(args, **kw)
            self.g['run'] = transient_bus
            self.assert_clean_on_refused('无法查询 xq-proxy.service 状态：Failed to connect to bus: Host is down')
            self.g['run'] = run
        with self.subTest('OFF: bus error alongside confirmed rule residue still reports confirmed residue'):
            self.reset()
            self.enabled.unlink()
            self.kernel.core_state_error = bus_err
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.kernel.core_state_error = None
        with self.subTest('OFF and ON: transitional ActiveState is residue on OFF and non-healthy on ON'):
            for state, sub in (('activating', 'auto-restart'), ('deactivating', 'stop-sigterm'), ('reloading', 'reload')):
                self.make_off()
                self.kernel.core_active_state = (state, sub)
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('代理状态：OFF，但存在残留配置', output)
                self.assertIn(f'{state}（{sub}）', output)
                self.reset()
                self.kernel.core_active_state = (state, sub)
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('ON，但配置异常', output)
                self.assertIn(f'{state}（{sub}）', output)
        with self.subTest('ON: bus error reports inability to verify core state'):
            self.reset()
            self.kernel.core_state_error = bus_err
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('ON，但配置异常', output)
            self.assertIn('无法查询 xq-proxy.service 状态：Failed to connect to bus: Host is down', output)

    def test_boot_reset_unit_diagnostic_warns_on_status_without_blocking_on_off_or_boot_off(self):
        cases = (
            ('disabled', {'UnitFileState': 'disabled'}, '未启用开机自启（UnitFileState=disabled）'),
            ('not-found', {'LoadState': 'not-found'}, '未正常加载（LoadState=not-found）'),
            ('wrong path', {'FragmentPath': '/run/systemd/system/xq-proxy-boot.service'}, '加载自 /run/systemd/system/'),
            ('drop-in', {'DropInPaths': '/etc/systemd/system/xq-proxy-boot.service.d/override.conf'}, 'drop-in 覆盖'),
            ('daemon-reload needed', {'NeedDaemonReload': 'yes'}, 'NeedDaemonReload=yes'),
        )
        for label, patch_unit, expected in cases:
            with self.subTest(label):
                self.reset()
                self.kernel.boot_unit.update(patch_unit)
                # Standalone status (ON) exits 1, keeps headline & DNS probe, emits 开机复位 line without 建议执行 xq_proxyon.
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('代理状态：已开启（公网经代理；私网直连）', output)
                self.assertIn('配置检查：DNS 入口、接管规则、路由和运行版本正常', output)
                self.assertIn('默认 DNS 连通性：成功', output)
                self.assertIn('开机复位：', output)
                self.assertIn(expected, output)
                self.assertNotIn('建议执行：xq_proxyon', output)
                # OFF and boot-off still complete and return 0 without touching or querying the boot unit.
                self.kernel.calls.clear()
                off_code, off_out = self.capture('off')
                self.assertEqual(off_code, 0, off_out)
                self.assertIn('代理状态：已关闭（恢复原网络）', off_out)
                self.assertEqual([call for call in self.kernel.calls if 'xq-proxy-boot.service' in call], [])
                # Standalone status (OFF) exits 1 with clean OFF headline + 开机复位 diagnostic.
                off_st, off_st_out = self.capture('status')
                self.assertEqual(off_st, 1, off_st_out)
                self.assertIn('代理状态：已关闭（恢复原网络）', off_st_out)
                self.assertIn(expected, off_st_out)
                # Clean ON still succeeds and returns 0 while printing the boot diagnostic.
                on_code, on_out = self.capture('on')
                self.assertEqual(on_code, 0, on_out)
                self.assertIn(expected, on_out)
        with self.subTest('systemctl error querying boot unit'):
            self.reset()
            self.kernel.boot_show_error = (1, 'Failed to connect to bus')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('开机复位：无法核实', output)

    def test_unprivileged_fingerprint_and_quick_status_touch_no_root_paths_or_syslog(self):
        def forbidden(*args, **kwargs):
            raise AssertionError('unprivileged query touched root-only state or namespace')
        units = self.root/'units'
        units.mkdir()
        for name in ('xq-proxy.service', 'xq-proxy-boot.service'):
            (units/name).write_text('[Unit]\n')
        self.kernel.boot_unit['FragmentPath'] = str(units/'xq-proxy-boot.service')
        shutil.rmtree(self.lock_dir)
        self.g.update(os=Euid(1000), INSTALLED=str(CONTROLLER), UNIT_DIR=units,
                      ENABLED=SimpleNamespace(exists=forbidden), load=forbidden,
                      STATEFILE=SimpleNamespace(exists=forbidden, read_text=forbidden),
                      NETNS=self.root/'forbidden-netns', PID1=SimpleNamespace(__truediv__=forbidden))
        self.syslog.records.clear()
        for argv in (['xq-proxyctl', 'fingerprint'], ['xq-proxyctl', 'status', '--fingerprint']):
            code, out, err = self.run_entry(None, argv=argv)
            self.assertEqual((code, err), (0, ''), out)
            self.assertEqual(len(out.splitlines()), 5)
        # Healthy ON quick status as ordinary user: exits 0, shows scope disclaimer, touches no root state or lock.
        code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual((code, err), (0, ''), out)
        self.assertIn('未核查 nft 防直连规则、conntrack', out)
        self.assertIn('运行期标记：存在（ON）', out)
        self.assertFalse(os.path.lexists(self.lock_dir))
        self.assertEqual(self.syslog.records, [])
        # Missing core account while ON -> quick status fails closed (exit 1).
        def no_user(_):
            raise KeyError('xq-proxy')
        self.g['pwd'] = SimpleNamespace(getpwnam=no_user)
        code, out, _ = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual(code, 1, out)
        self.assertIn('专用账号 xq-proxy 不存在', out)
        self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=999))
        # Missing IPv6 blocking rule while ON -> quick status fails closed (exit 1).
        saved_rules6 = list(self.kernel.rules6)
        self.kernel.rules6 = [r for r in self.kernel.rules6 if r.get('priority') != 18402]
        code, out, _ = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual(code, 1, out)
        self.assertIn('IPv6 阻断路由规则缺失或不匹配', out)
        self.kernel.rules6 = saved_rules6
        # Missing runtime marker while core/routes are still ON -> quick status fails closed (exit 1).
        self.runtime.unlink()
        code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual((code, err), (1, ''), out)
        # Clean OFF except leftover IPv6 rule -> quick status fails closed (exit 1).
        self.kernel.clear()
        self.kernel.rules6.append({'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'})
        code, out, _ = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual(code, 1, out)
        self.assertIn('策略路由残留', out)
        # Clean OFF quick status -> exits 0.
        self.kernel.clear()
        code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual((code, err), (0, ''), out)
        self.assertIn('运行期标记：不存在（OFF）', out)
        self.assertEqual(self.syslog.records, [])

    def test_revision_d_off_status_tells_unverifiable_from_residue(self):
        """2026-12-09 (revision D, item 20a): an OFF whose listing fails is "cannot be checked", not
        residue to clean up with xq_proxyoff; with residue found as well it is residue."""
        rules = self.g['rules']

        def no_ipv4_listing(family):
            if family == '-4':
                raise RuntimeError('ip -N -j -4 rule show 失败（exit 1）')
            return rules(family)
        self.make_off()
        self.g['rules'] = no_ipv4_listing
        outcome = {}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = self.g['status'](outcome)
        output = out.getvalue()
        self.assertEqual(result, 1, output)
        self.assertIn('代理状态：OFF，但无法核实是否还有残留', output)
        self.assertIn('检查异常：无法列出 -4 策略路由：ip -N -j -4 rule show 失败（exit 1）', output)
        self.assertIn('建议执行：先查明上面无法核实的原因（列出它们的命令能否执行），再执行 xq_proxystatus 复查', output)
        self.assertNotIn('xq_proxyoff 清理残留配置', output)
        self.assertTrue(outcome['residue'], 'OFF still does not call it clean')
        with self.subTest('residue found beside it'):
            self.kernel.rules6.append({'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'})
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)

    def test_revision_d_off_status_names_a_tun_of_someone_elses(self):
        """2026-12-09 (revision D, item 20d): a device of the TUN's name with no core running is what a
        first ON refuses; status OFF names it, as what keeps ON from starting, not as residue."""
        self.make_off()
        self.kernel.foreign_links = ['xq-tun']
        outcome = {}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = self.g['status'](outcome)
        output = out.getvalue()
        self.assertEqual(result, 1, output)
        self.assertIn('代理状态：OFF，但开启会被拒绝', output)
        self.assertIn('检查异常：已有名为 xq-tun 的网络接口，而代理核心没有运行：它不是本功能的；xq_proxyon 会因此拒绝启用。'
                      '请先查明是哪个程序创建了它（ip -d link show xq-tun）', output)
        self.assertIn('建议执行：先处理上面列出的问题（xq_proxyoff 不会删除不属于本功能的连接或网络接口），再执行 xq_proxyon', output)
        self.assertFalse(outcome['residue'], 'not this feature\'s: an OFF over it completes')
        with self.subTest('as the first ON judges it'):
            self.assertRaisesRegex(RuntimeError, '^已有名为 xq-tun 的网络接口，而代理核心没有运行：它不是本功能的；拒绝启用。',
                                   self.g['foreign_tun'])
        with self.subTest('links that cannot be listed'):
            def failed():
                raise RuntimeError('ip -j link show 失败')
            with mock.patch.dict(self.g, {'tun_exists': failed}):
                result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：无法检查是否已有名为 xq-tun 的网络接口（ip -j link show 失败），xq_proxyon 会因此拒绝启用', output)
        with self.subTest('the TUN of a core still running is the core\'s'):
            self.reset()
            self.enabled.unlink()           # the switch OFF, the core and its TUN not yet gone: residue
            self.assertTrue(self.kernel.core and self.kernel.link_up)
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertNotIn('已有名为 xq-tun 的网络接口', output)
        with self.subTest('none there: clean'):
            self.reset()
            self.make_off()
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)

    def test_revision_d_off_quick_status_leaves_someone_elses_routing_to_them(self):
        """2026-12-09 (revision D, item 20c): OFF --quick fails on wrong routing only into this feature's
        TUN or table; a VPN's is a note, as the full status does not count it either."""
        self.make_off()
        result, output = self.capture('quick_status')
        self.assertEqual(result, 0, output)
        self.add_rules('-4', {'priority': 5270, 'src': 'all', 'table': '52'})
        self.kernel.foreign_route_devices = {'52': 'tailscale0'}
        result, output = self.capture('quick_status')
        self.assertEqual(result, 0, output)
        self.assertIn('提示：OFF 态 UID 65534 到公网 1.1.1.1 实际走 tailscale0（表 52），不是本功能的 xq-tun 或表 20260：'
                      '多半是 VPN 等其他程序的路由，不算本功能的残留', output)
        self.assertNotIn('快速检查异常', output)
        result, output = self.capture('status')
        self.assertEqual(result, 0, output)
        with self.subTest('into a device of the TUN\'s name'):
            self.kernel.foreign_route_devices = {'52': 'xq-tun'}
            result, output = self.capture('quick_status')
            self.assertEqual(result, 1, output)
            self.assertIn('快速检查异常：内核选路不符：OFF 态 UID 65534 到公网 1.1.1.1，实际走 xq-tun（表 52），应走 eth0（表 main）',
                          output)

    def is_mutation(self, call):
        return call in self.mutations_of([call])

    def mutations_of(self, calls):
        saved = self.kernel.calls
        try:
            self.kernel.calls = list(calls)
            return self.mutations()
        finally:
            self.kernel.calls = saved

    def test_off_converges_whichever_change_of_on_or_off_is_cut_short_or_fails(self):
        # Every command ON or OFF runs is, in turn, made to fail before taking effect (run() raises),
        # cut short before taking effect, or cut short right AFTER taking effect in the kernel
        # ("生效后中断"): status never reports a dirty/incomplete state as healthy/clean, retrying ON
        # directly after an interrupted ON converges to 0, and OFF always converges to a clean OFF
        # from which the next ON succeeds.
        def first_on():
            self.make_off()
        def new_gateway():
            self.kernel.main_routes = [{'dst': 'default', 'gateway': '172.21.32.9', 'dev': 'eth0'},
                                       {'dst': '172.21.32.0/20', 'dev': 'eth0'}]
        def new_account():
            self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=1001))
            self.kernel.core = self.kernel.link_up = False
            self.kernel.listener_uid = 1001
        scenarios = (('first ON', first_on, 'on'), ('repeated ON, new gateway', new_gateway, 'on'),
                     ('repeated ON, core account made again', new_account, 'on'), ('OFF', lambda: None, 'off'))
        for label, arrange, action in scenarios:
            self.reset()
            arrange()
            result, output = self.capture(action)
            self.assertEqual(result, 0, output)
            total_calls = len(self.kernel.calls)
            self.assertGreater(total_calls, 5, label)
            for index in range(total_calls):
                for how in ('fails', 'after'):
                    with self.subTest(label, call=index, how=how):
                        self.reset()
                        arrange()
                        seen = []
                        def before(args, data):
                            seen.append(args)
                            if how == 'fails' and len(seen) == index + 1:
                                self.kernel.on_call = None
                                raise RuntimeError(' '.join(args) + '：35 秒内没有完成')
                        def after(args, data):
                            if how == 'after' and len(seen) == index + 1:
                                self.kernel.after_call = None
                                raise Interrupted(' '.join(args))
                        self.kernel.on_call = before
                        self.kernel.after_call = after
                        with contextlib.suppress(Interrupted, RuntimeError), contextlib.redirect_stdout(io.StringIO()):
                            self.g[action]()
                        self.kernel.on_call = self.kernel.after_call = None
                        stopped_at = seen[-1] if seen else None
                        # Whenever an incomplete ON or any OFF residue exists, status must return 1.
                        has_incomplete_on = self.enabled.exists() and self.load_state().get('phase') != 'active'
                        has_off_residue = not self.enabled.exists() and bool(self.g['off_residue']())
                        if has_incomplete_on or has_off_residue:
                            self.assertEqual(self.capture('status')[0], 1, stopped_at)
                        if action == 'on':
                            # Retrying ON directly must converge to a healthy ON.
                            saved_world = (copy.deepcopy(self.kernel.rules4), copy.deepcopy(self.kernel.rules6),
                                           copy.deepcopy(self.kernel.routes4), copy.deepcopy(self.kernel.routes6),
                                           self.kernel.guard, self.kernel.table, self.kernel.core, self.kernel.link_up,
                                           self.kernel.invocation, self.kernel.main_pid,
                                           self.statefile.read_bytes() if self.statefile.exists() else None,
                                           self.enabled.exists(), self.runtime.exists(),
                                           self.config.read_bytes() if self.config.exists() else None,
                                           self.record.read_bytes() if self.record.exists() else None)
                            result, output = self.capture('on')
                            self.assertEqual(result, 0, f'retry ON after {how} {stopped_at}: {output}')
                            # Restore the interrupted state so we also prove OFF converges from it.
                            (self.kernel.rules4, self.kernel.rules6, self.kernel.routes4, self.kernel.routes6,
                             self.kernel.guard, self.kernel.table, self.kernel.core, self.kernel.link_up,
                             self.kernel.invocation, self.kernel.main_pid, state_bytes, en, rt, cfg, rec) = saved_world
                            for path, data in ((self.statefile, state_bytes), (self.config, cfg), (self.record, rec)):
                                path.write_bytes(data) if data is not None else path.unlink(missing_ok=True)
                            self.enabled.write_text('on\n') if en else self.enabled.unlink(missing_ok=True)
                            self.runtime.write_text('on\n') if rt else self.runtime.unlink(missing_ok=True)
                        result, output = self.capture('off')
                        self.assertEqual(result, 0, f'{how} {stopped_at}: {output}')
                        self.assertFalse([rule for rule in self.kernel.rules4 if rule['priority'] in RESERVED4], stopped_at)
                        self.assertFalse([rule for rule in self.kernel.rules6 if rule['priority'] in RESERVED6], stopped_at)
                        self.assertEqual((self.kernel.routes4, self.kernel.routes6, self.kernel.guard, self.kernel.core),
                                         ([], [], False, False), stopped_at)
                        self.assertFalse(self.enabled.exists() or self.runtime.exists(), stopped_at)
                        result, output = self.capture('status')
                        self.assertEqual(result, 0, f'{how} {stopped_at}: {output}')
                        result, output = self.capture('on')
                        self.assertEqual(result, 0, f'{how} {stopped_at}: {output}')

    # ---- 2026-12-10 (revision E, item 5): xq-proxyctl check, the verdict as one exit status

    def check_entry(self, *argv):
        """xq-proxyctl check (or argv) as sudo runs it: the real main() and __main__ block, effective UID 0,
        the real control lock."""
        self.g['os'] = Euid(0)
        return self.run_entry(None, argv=['xq-proxyctl', *(argv or ('check',))])

    def verdict(self, output):
        """check's own lines, from its result on: status' lines come before them."""
        lines = output.splitlines()
        starts = [index for index, line in enumerate(lines) if line.startswith('检查结果：')]
        self.assertEqual(len(starts), 1, output)
        return lines[starts[0]:]

    def test_revision_e_check_says_3_for_off_after_a_status_that_sends_nothing(self):
        """2026-12-10 (revision E, item 5): OFF is 3, after the whole status OFF, which sends no packet (no
        default DNS or upstream probe) and changes nothing: one line for an OFF with nothing listed (direct
        by design), another for one with something listed, never the first over residue."""
        for label, residue, last in (('clean OFF', False, CHECK_OFF_CLEAN),
                                     ('OFF with a rule of this feature left', True, CHECK_OFF_LISTED)):
            with self.subTest(label):
                self.reset()
                self.make_off()
                if residue:
                    self.kernel.rules6.append({'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'})
                before = self.switch_state()
                code, out, err = self.check_entry()
                self.assertEqual((code, err), (3, ''), out)
                self.assertEqual(self.verdict(out), [last])
                self.assertIn('代理状态：OFF，但存在残留配置' if residue else '代理状态：已关闭（恢复原网络）', out)
                self.assertEqual((self.probes, self.kernel.handshakes, self.syslog.records, self.mutations()),
                                 ([], [], [], []))
                self.assertFalse([call for call in self.kernel.calls if call[0] == 'runuser'])
                self.assertEqual(self.switch_state(), before)

    def test_revision_e_check_says_0_for_a_complete_and_healthy_on_alone(self):
        """2026-12-10 (revision E, item 5): 0 exactly when status says 0 while ON, its default DNS probe
        included: the whole status first, then the result; nothing changed, nothing recorded."""
        code, out, err = self.check_entry()
        self.assertEqual((code, err), (0, ''), out)
        self.assertIn('代理状态：已开启（公网经代理；私网直连）', out)
        self.assertIn('默认 DNS 连通性：' + PROBE_OK[1], out)
        self.assertEqual(self.verdict(out), [CHECK_HEALTHY_LINE])
        self.assertEqual((self.probes, self.kernel.handshakes, self.syslog.records), ([4], [], []))
        self.assertEqual(self.mutations(), [])

    def test_revision_e_check_says_1_while_a_verified_guard_keeps_traffic_from_going_direct(self):
        """2026-12-10 (revision E, item 5): ON, the loaded guard verified as the one on record ('full', 'stale',
        'blocking'), and something wrong besides: traffic or DNS may fail, but nothing goes direct. A default
        DNS probe that fails is followed by the upstream probe (item 18) here as in status."""
        def core_stopped():
            self.kernel.core = False
            self.kernel.tun_gone()
        def vpn_ahead():
            self.add_rules('-4', {'priority': 100, 'src': 'all', 'table': '51820'})
            self.kernel.foreign_route_devices = {'51820': 'wg0'}
        def default_dns_fails():
            self.probe_result = TIMED_OUT
            self.g['time'] = Clock()
        cases = (('core stopped, its TUN gone', core_stopped, '检查异常：代理核心未运行'),
                 ('default DNS fails', default_dns_fails, CORE_SUSPECT),
                 ('block-only guard of an ON not completed', self.record_blocking_guard,
                  'DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）'),
                 ('guard loaded by an earlier controller version',
                  lambda: self.patch_state(guard_source=sha256('earlier')), '检查异常：' + STALE_GUARD),
                 ('a rule of someone else\'s ahead of ours', vpn_ahead,
                  '检查异常：内核选路不符：UID 65534 到公网 1.1.1.1，实际走 wg0（表 51820），应走 xq-tun（表 20260）'),
                 ('boot reset unit disabled', lambda: self.kernel.boot_unit.update(UnitFileState='disabled'),
                  '开机复位：异常 — xq-proxy-boot.service 未启用开机自启（UnitFileState=disabled）'))
        for label, setup, said in cases:
            with self.subTest(label):
                self.reset()
                setup()
                code, out, err = self.check_entry()
                self.assertEqual((code, err), (1, ''), out)
                self.assertIn(said, out)
                self.assertEqual(self.verdict(out), [CHECK_BLOCKED_LINE])
                self.assertEqual(self.mutations(), [])

    def test_revision_e_check_says_2_for_an_on_whose_guard_cannot_be_verified(self):
        """2026-12-10 (revision E, item 5): ON with the guard gone, not what was loaded, or not to be listed:
        no claim of safety, 2, with what is at risk and what mends it, as status advises. That changed rules
        do not necessarily let traffic out directly is said on its own line."""
        failure = (1, 'netlink: Error: cache initialization failed: Operation not permitted')
        def accept_inserted():
            # nft insert rule inet xq_proxy output oifname "eth0" accept: everything out by eth0, directly.
            line = '        oifname "lo" counter accept\n'
            self.assertIn(line, self.kernel.table)
            self.kernel.table = self.kernel.table.replace(line, '        oifname "eth0" accept\n' + line, 1)
        def public_in_the_private_set():
            # nft add element inet xq_proxy lan_v4 { 1.1.1.1 }: one public address let out directly.
            elements = 'elements = { 10.0.0.0/8,'
            self.assertIn(elements, self.kernel.table)
            self.kernel.table = self.kernel.table.replace(elements, 'elements = { 1.1.1.1, 10.0.0.0/8,', 1)
        def stateless_listing_fails():
            run = self.kernel.run
            def failing(args, **kwargs):
                if tuple(args) == ('/usr/sbin/nft', '--stateless', 'list', 'table', 'inet', 'xq_proxy'):
                    raise RuntimeError('/usr/sbin/nft --stateless list table inet xq_proxy：35 秒内没有完成')
                return run(args, **kwargs)
            self.g['run'] = failing
        cases = (('nft flush ruleset', lambda: self.lose_guard('table deleted'), [CHECK_MISSING_LINE, REBUILD]),
                 ('nft flush chain', lambda: self.lose_guard('chain flushed'), [CHECK_ALTERED_LINE, ALTERED_NOTE, RELOAD]),
                 ('an accept rule inserted', accept_inserted, [CHECK_ALTERED_LINE, ALTERED_NOTE, RELOAD]),
                 ('a public address in the private set', public_in_the_private_set,
                  [CHECK_ALTERED_LINE, ALTERED_NOTE, RELOAD]),
                 ('nft cannot list its tables', lambda: setattr(self.kernel, 'tables_error', failure),
                  [CHECK_UNVERIFIED_LINE, FIND_OUT]),
                 ('the guard cannot be listed', stateless_listing_fails, [CHECK_UNVERIFIED_LINE, FIND_OUT]))
        for label, damage, verdict in cases:
            with self.subTest(label):
                self.reset()
                damage()
                code, out, err = self.check_entry()
                self.assertEqual((code, err), (2, ''), out)
                self.assertIn('代理状态：ON，但配置异常', out)
                self.assertEqual(self.verdict(out), verdict)
                self.assertEqual((self.mutations(), self.kernel.handshakes, self.probes), ([], [], []))

    def test_revision_e_check_says_2_over_a_record_set_aside_and_names_off_to_finish(self):
        """2026-12-10 (revision E, item 5): the record an OFF over an unreadable state.json leaves names no
        guard digest: whatever guard is loaded is not verified, 2; xq_proxyoff finishes it (ON refuses)."""
        recovery = {'phase': 'disabling', 'unreadable_recovery': True, 'dns_zone': 20262, 'dns_mark': DNS_MARK,
                    'dns_port': 40, 'dns_active': False, 'host': '172.21.32.1', 'interface': 'eth0'}
        for label, guard, verdict in (('its guard still loaded', True, [CHECK_ALTERED_LINE, ALTERED_NOTE, FINISH_OFF]),
                                      ('its guard gone', False, [CHECK_MISSING_LINE, FINISH_OFF])):
            with self.subTest(label):
                self.reset()
                self.save(recovery)
                if not guard:
                    self.lose_guard('table deleted')
                code, out, err = self.check_entry()
                self.assertEqual((code, err), (2, ''), out)
                self.assertIn('检查异常：状态记录曾因损坏改名留存，上一次 xq_proxyoff 尚未完成清理。请执行 xq_proxyoff 完成关闭', out)
                self.assertIn('建议执行：xq_proxyoff 完成关闭恢复普通网络', out)
                self.assertEqual(self.verdict(out), verdict)

    def test_revision_e_check_never_says_0_or_1_without_the_guard_verified(self):
        """2026-12-10 (revision E, item 5), the invariant above all: whatever status returns, 0 and 1 only for
        a guard verified as the one on record ('full', 'stale', 'blocking'), 0 only for 'full' with status 0;
        any other condition, one status could not name or one this version does not know, is 2."""
        verified = {'full', 'stale', 'blocking'}
        for condition in ('full', 'stale', 'blocking', 'missing', 'altered', 'unknown', None, 'something new'):
            for result in (0, 1):
                for recovery in (False, True):
                    with self.subTest(condition=condition, status=result, recovery=recovery):
                        def status(outcome=None, local_only=False, **kwargs):
                            self.assertEqual((local_only, kwargs), (False, {}))     # the whole status
                            outcome.update(enabled=True, condition=condition, recovery=recovery)
                            return result
                        self.g['status'] = status
                        # The guard found again as status found it (any of these conditions).
                        self.g['guard_unchanged'] = lambda found: found == condition
                        code, out = self.capture('check')
                        expected = 0 if (condition, result) == ('full', 0) else 1 if condition in verified else 2
                        self.assertEqual(code, expected, out)
                        self.assertTrue(self.verdict(out)[0].startswith(f'检查结果：{expected}（'), out)
        # The real status tells check whether it found ON and the condition it found.
        outcome = {}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.original['status'](outcome), 0)
        self.assertEqual((outcome['enabled'], outcome['condition'], outcome['recovery']), (True, 'full', False))

    def test_revision_e_check_is_skipped_at_once_while_another_controller_holds_the_lock(self):
        """2026-12-10 (revision E, item 5): another controller's run (on, off, status, boot-off or check) is no
        failure, and check never waits for it: 4 at once, one line, nothing read, run or recorded. Its own
        run holds the lock as every other command's does."""
        clock = Clock()
        self.g['time'] = clock
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.as_root('status'), 0)     # the lock, as any command before leaves it
        lock = self.lock_dir/'lock'
        def waited(*_):
            raise AssertionError('check waited for the lock')
        signal.signal(signal.SIGALRM, waited)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.SIG_DFL)
        self.addCleanup(signal.alarm, 0)
        signal.alarm(20)
        with open(lock, 'rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            for label, prepare in (('ON', lambda: None), ('OFF', self.make_off)):
                prepare()
                self.kernel.calls.clear()
                self.probes.clear()
                self.syslog.records.clear()
                clock.slept, before = [], self.switch_state()
                code, out, err = self.check_entry()
                self.assertEqual((code, out, err), (4, CHECK_BUSY + '\n', ''), label)
                self.assertEqual((self.kernel.calls, clock.slept, self.probes, self.syslog.records),
                                 ([], [], [], []), label)
                self.assertEqual(self.switch_state(), before, label)
        signal.alarm(0)
        # Its own run: another controller's try for the lock fails while check runs.
        self.reset()
        tried = []
        def status(outcome=None, **kwargs):
            with open(self.lock_dir/'lock', 'rb') as another:
                try:
                    fcntl.flock(another, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    tried.append('free')
                except BlockingIOError:
                    tried.append('held')
            outcome.update(enabled=True, condition='full', recovery=False)
            return 0
        self.g['status'] = status
        code, out, err = self.check_entry()
        self.assertEqual((code, out, err, tried), (0, CHECK_HEALTHY_LINE + '\n', '', ['held']))

    def test_revision_e_check_says_2_when_it_cannot_complete(self):
        """2026-12-10 (revision E, item 5): a check that reaches no verdict makes no claim of safety: 2, never 1,
        with what any command prints on stderr and records then (an ordinary account: the one message, nothing
        looked at or recorded; outside the host's namespace: refused, recorded; arguments check does not take;
        a failure on the way: recorded), and its own last line on stdout, with a short reason. No hint for an
        ON or OFF that failed: check changed nothing. Every other command keeps 1, and the hint, for the same."""
        with self.subTest('an ordinary account'):
            def looked_at(*args, **kwargs):
                raise AssertionError('the controller looked at root\'s state')
            self.g.update(os=Euid(1000), ENABLED=SimpleNamespace(exists=looked_at), load=looked_at)
            self.kernel.calls.clear()
            for argv in (['check'], ['check', '--now']):
                code, out, err = self.run_entry(None, argv=['xq-proxyctl', *argv])
                self.assertEqual((code, out, err), (2, CHECK_UNFINISHED.format('需要 root 权限，请用 sudo 执行') + '\n',
                                                    'xq-proxy: ' + NEED_ROOT + '\n'), argv)
            code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status'])
            self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + NEED_ROOT + '\n'))
            self.assertEqual((self.syslog.records, self.kernel.calls), ([], []))
        with self.subTest('another network namespace'):
            self.reset()
            other = self.host/'other-net'
            other.write_text('')
            (self.host/'self-net').unlink()
            (self.host/'self-net').symlink_to(other)
            said = '当前不在宿主（PID 1）的网络命名空间中：这里的规则和路由不是开关和记录所描述的；拒绝执行'
            code, out, err = self.check_entry()
            self.assertEqual((code, out, err), (2, CHECK_UNFINISHED.format(said.split('；')[0]) + '\n',
                                                'xq-proxy: ' + said + '\n'))
            self.assertEqual((self.syslog.records, self.kernel.calls),
                             ([(syslog.LOG_WARNING, 'controller refused: ' + said)], []))
        with self.subTest('arguments check does not take'):
            self.reset()
            for argv in (['check', 'extra'], ['check', '--upstream'], ['check', '--local']):
                code, out, err = self.check_entry(*argv)
                self.assertEqual((code, out), (2, CHECK_UNFINISHED.format('参数不对：check 不接受其他参数') + '\n'), argv)
                self.assertTrue(err.startswith('xq-proxy: ' + USAGE + '\n'), err)
            # check is the command itself, never an argument of another: that one's usage error, 1, no
            # result line.
            code, out, err = self.check_entry('status', 'check')
            self.assertEqual((code, out), (1, ''), err)
            self.assertTrue(err.startswith('xq-proxy: ' + USAGE + '\n'), err)
            self.assertEqual(self.g['UNPRIVILEGED_ARGS'],
                             (('fingerprint',), ('status', '--fingerprint'), ('status', '--quick')))
        with self.subTest('a state record that cannot be read'):
            self.reset()
            self.statefile.write_text('{"phase": "act')
            code, out, err = self.check_entry()
            self.assertEqual(code, 2, err)
            self.assertTrue(err.startswith(f'xq-proxy: 状态记录 {self.statefile} 无法读取（'), err)
            self.assertEqual(err.count('\n'), 1, err)       # the message alone: no hint
            # Its first clause, without the details in brackets: short enough for one line.
            reason = f'状态记录 {self.statefile} 无法读取'
            self.assertEqual(out, CHECK_UNFINISHED.format(reason if len(reason) <= 80 else reason[:79] + '…') + '\n')
            self.assertEqual([priority for priority, _ in self.syslog.records], [syslog.LOG_ERR])
            self.assertTrue(self.syslog.records[0][1].startswith('controller failed: 状态记录 '), self.syslog.records)
        for command, failed, hint in (('check', 2, ''), ('status', 1, OFF_HINT + '\n')):
            with self.subTest('a failure on the way', command=command):
                self.reset()
                def broken(*args, **kwargs):
                    raise RuntimeError('simulated failure')
                self.g['configuration_issues'] = broken
                code, out, err = self.check_entry(command)
                self.assertEqual((code, err), (failed, 'xq-proxy: simulated failure\n' + hint), out)
                self.assertEqual(out.endswith(CHECK_UNFINISHED.format('simulated failure') + '\n'), command == 'check')
                self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: simulated failure')])

    # ---- 2026-12-10 (revision E, item 18): the upstream probe, past the core

    def test_revision_e_a_failed_default_dns_probe_is_followed_by_the_same_query_past_the_core(self):
        """2026-12-10 (revision E, item 18): an ON complete whose default DNS probe fails runs the core's DNS
        path (DOH_PROBE) as the core account straight to Karing, once the kernel is seen to route it there
        directly. It answers, and the default DNS probed once more still fails, the core running as the same
        process: the core is the suspect, and the remedy restarts it fail-closed. The exit status stays 1,
        and one journal record carries all three probes."""
        self.probe_result = TIMED_OUT
        self.g['time'] = Clock()
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        lines = output.splitlines()
        failed = lines.index('配置完整，但默认 DNS 探测失败；请检查上游和服务日志。')
        self.assertEqual(lines[failed + 1:], [UPSTREAM_OK + TOOK, RERUN + TIMED_OUT[1], CORE_SUSPECT])
        (attempt,) = self.kernel.handshakes
        self.assert_doh_attempt(attempt)
        self.assertEqual(self.probes, [4, 4])
        # The core account's route to Karing, asked again right before the probe: by eth0, in main.
        self.assertEqual(self.kernel.calls[self.handshake_index() - 1], CORE_TO_KARING)
        self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: 10.255.255.254: '
                                                'timed out; upstream DoH probe as xq-proxy: ' + UPSTREAM_OK[len(UPSTREAM):]
                                                + TOOK + '；默认 DNS 复测：10.255.255.254: timed out')])
        self.assertEqual(self.mutations(), [])

    def test_revision_e_each_upstream_stage_that_fails_points_at_karing_or_its_node(self):
        """2026-12-10 (revision E, item 18): the upstream probe fails where Karing or its node fails, in a first
        ON's words for the stage and the seconds it took, with what that means: not the WSL core. One that
        cannot run as the core account says so, and that it tells nothing of the upstream, with no verdict.
        The exit status is 1 either way, and the record says what failed."""
        target = 'cloudflare-dns.com（1.1.1.1:443）'
        cases = (('Karing not listening', {'karing_connect_error': ConnectionRefusedError(111, 'Connection refused')},
                  KARING_FAILED + REFUSED,
                  '判断：Windows 上的 Karing 没有响应（未运行，或端口 4066 不通）：故障多半在 Karing' + NOT_THE_CORE),
                 ('not a SOCKS5 server', {'karing_reply': b'HT'}, KARING_FAILED + 'unexpected SOCKS5 reply 4854',
                  '判断：端口 4066 上的不是无认证的 SOCKS5 服务：故障多半在 Karing 的设置' + NOT_THE_CORE),
                 ('CONNECT refused', {'connect_reply': b'\x05\x05\x00\x01' + bytes(6)},
                  'Karing 172.21.32.1:4066 没有接受到 ' + target + ' 的代理连接：SOCKS5 CONNECT reply code 5',
                  '判断：Karing 没有接受到 DoH 服务器的代理连接：故障多半在 Karing 或它的节点' + NOT_THE_CORE),
                 ('TLS reset by a dead node', {'tls_error': ConnectionResetError(104, 'Connection reset by peer')},
                  '经 Karing 与 ' + target + ' 的 TLS 失败（节点不可用、订阅失效或被拦截）：'
                  'ConnectionResetError: [Errno 104] Connection reset by peer',
                  '判断：经 Karing 的 TLS 失败：故障多半在 Karing 当前的节点或订阅（节点不可用、订阅失效或被拦截）' + NOT_THE_CORE),
                 ('no DoH answer', {'doh_reply': lambda query: b'HTTP/1.1 502 Bad Gateway\r\n\r\n'},
                  '经 Karing 向 ' + target + ' 的 DoH 查询没有得到应答：DoH HTTP status HTTP/1.1 502 Bad Gateway',
                  '判断：经 Karing 连上了 DoH 服务器，但没有得到 DNS 应答：故障多半在节点或 DoH 服务' + NOT_THE_CORE),
                 ('runuser fails', {'runuser_error': (1, 'runuser: cannot set groups: Operation not permitted\n')},
                  '无法以 xq-proxy 身份执行 Karing 握手检查：runuser: cannot set groups: Operation not permitted', None))
        for label, upstream, found, verdict in cases:
            with self.subTest(label):
                self.reset()
                self.probe_result = TIMED_OUT
                self.g['time'] = Clock()
                vars(self.kernel).update(upstream)
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                lines = output.splitlines()
                failed = lines.index('配置完整，但默认 DNS 探测失败；请检查上游和服务日志。')
                shown = found + (TOOK if verdict else UNTOLD)
                self.assertEqual(lines[failed + 1:], [UPSTREAM + shown, *([verdict] if verdict else [])])
                self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: '
                                                        '10.255.255.254: timed out; upstream DoH probe as xq-proxy: ' + shown)])
                self.assertEqual(self.mutations(), [])

    def test_revision_e_the_upstream_probe_never_goes_through_the_core(self):
        """2026-12-10 (revision E, item 18): the probe runs only while the kernel routes the core account's
        connection to Karing directly (eth0, main), never into the TUN of a core that may be the fault, and
        only as that account: otherwise no runuser at all, and status says why it did not probe."""
        diverted = {'priority': 300, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': '20260'}
        with self.subTest('diverted into the TUN between the checks and the probe'):
            # path_issues() asks the same route: only a change after it meets the probe's own check.
            def probe_then_divert(timeout=4):
                self.add_rules('-4', diverted)
                return (False, '10.255.255.254: timed out')
            self.g['dns_probe'] = probe_then_divert
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            said = ('未探测：核心账号 xq-proxy（UID 999）到 Karing 172.21.32.1:4066 的选路不是直连：'
                    '实际走 xq-tun（表 20260），应走 eth0（表 main）')
            self.assertEqual(output.splitlines()[-1], UPSTREAM + said)
            self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: '
                                                    '10.255.255.254: timed out; upstream DoH probe as xq-proxy: ' + said)])
            self.assertEqual(self.kernel.handshakes, [])
            self.assertFalse([call for call in self.kernel.calls if call[0] == 'runuser'])
        with self.subTest('by the physical interface, but from someone else\'s table'):
            # The interface alone is not the premise: a route of another table may lead anywhere by it.
            self.reset()
            self.add_rules('-4', {'priority': 300, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': '77'})
            self.kernel.foreign_route_devices = {'77': 'eth0'}
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM + '未探测：核心账号 xq-proxy（UID 999）到 Karing '
                             '172.21.32.1:4066 的选路不是直连：实际走 eth0（表 77），应走 eth0（表 main）')
            self.assertEqual(self.kernel.handshakes, [])
            self.assertFalse([call for call in self.kernel.calls if call[0] == 'runuser'])
        with self.subTest('a route that cannot be looked up'):
            self.reset()
            self.kernel.route_get_error = (2, 'RTNETLINK answers: Operation not permitted')
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM + '未探测：核心账号 xq-proxy（UID 999）到 Karing '
                             '172.21.32.1:4066 的选路无法核实（RTNETLINK answers: Operation not permitted）')
            self.assertEqual(self.kernel.handshakes, [])
        with self.subTest('the core account gone'):
            self.reset()
            def no_user(_):
                raise KeyError('xq-proxy')
            self.g['pwd'] = SimpleNamespace(getpwnam=no_user)
            self.probe_result = (False, '10.255.255.254: timed out')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM + '未探测：专用账号 xq-proxy 不存在')
            self.assertEqual(self.kernel.handshakes, [])
        with self.subTest('no Karing on record, or no gateway while OFF'):
            self.reset()
            self.assertEqual(self.g['upstream_probe']({}, True), (None, '未探测：状态记录中没有 Karing 的地址和网卡'))
            self.kernel.main_routes = [{'dst': '172.21.32.0/20', 'dev': 'eth0'}]
            self.assertEqual(self.g['upstream_probe'](self.state, False),
                             (None, '未探测：无法确定 Karing 的地址（No physical IPv4 default gateway）'))
            self.assertEqual((self.kernel.handshakes, self.mutations()), ([], []))

    def test_revision_e_status_upstream_runs_the_probe_once_whatever_else_status_finds(self):
        """2026-12-10 (revision E, item 18): status --upstream runs the upstream probe ON or OFF, with or without
        issues, once (the one after a failed default DNS probe is that one), and fails when it fails or cannot
        run; the verdict on the core follows a failed default DNS probe alone, and so does the record. OFF
        probes the Karing an ON would take: the gateway now, not the one on record."""
        with self.subTest('ON, healthy'):
            self.g['time'] = Clock()
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 0, output)
            self.assertEqual(output.splitlines()[-2:], ['默认 DNS 连通性：' + PROBE_OK[1], UPSTREAM_OK + TOOK])
            self.assertEqual((len(self.kernel.handshakes), self.probes, self.syslog.records), (1, [4], []))
        with self.subTest('ON, healthy, but the node is dead'):
            self.reset()
            self.g['time'] = Clock()
            self.kernel.tls_error = ConnectionResetError(104, 'Connection reset by peer')
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM + '经 Karing 与 cloudflare-dns.com（1.1.1.1:443） 的 TLS 失败'
                             '（节点不可用、订阅失效或被拦截）：ConnectionResetError: [Errno 104] Connection reset by peer' + TOOK)
            self.assertNotIn('判断：', output)
            self.assertEqual(self.syslog.records, [])
        with self.subTest('ON, default DNS failing: one probe, not two'):
            self.reset()
            self.g['time'] = Clock()
            self.probe_result = TIMED_OUT
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-3:], [UPSTREAM_OK + TOOK, RERUN + TIMED_OUT[1], CORE_SUSPECT])
            self.assertEqual((len(self.kernel.handshakes), len(self.syslog.records)), (1, 1))
        with self.subTest('ON with issues: probed all the same'):
            self.reset()
            self.g['time'] = Clock()
            self.kernel.core = False
            self.kernel.tun_gone()
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-2:], [NOT_PROBED, UPSTREAM_OK + TOOK])
            self.assertEqual((len(self.kernel.handshakes), self.probes, self.syslog.records), (1, [], []))
        with self.subTest('OFF: the Karing an ON would take now'):
            self.reset()
            self.g['time'] = Clock()
            self.make_off()
            self.kernel.main_routes = [{'dst': 'default', 'gateway': '172.21.48.1', 'dev': 'eth0'},
                                       {'dst': '172.21.48.0/20', 'dev': 'eth0'}]
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 0, output)
            self.assertIn('原代理 IP：172.21.32.1', output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM_OK.replace('172.21.32.1', '172.21.48.1') + TOOK)
            (attempt,) = self.kernel.handshakes
            self.assertEqual(attempt['address'], ('172.21.48.1', 4066))
            self.assertIn(('ip','-N','-j','-4','route','get','172.21.48.1','uid','999','ipproto','tcp','dport','4066'),
                          self.kernel.calls)
            self.assertEqual((self.probes, self.syslog.records, self.mutations()), ([], [], []))
        with self.subTest('OFF, Karing not running'):
            self.reset()
            self.g['time'] = Clock()
            self.make_off()
            self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM + KARING_FAILED + REFUSED + TOOK)
        with self.subTest('as the command runs it'):
            self.reset()
            self.g['time'] = Clock()
            code, out, err = self.check_entry('status', '--upstream')
            self.assertEqual((code, err), (0, ''), out)
            self.assertEqual(out.splitlines()[-1], UPSTREAM_OK + TOOK)
            for argv in (['status', '--upstream', '--local'], ['status', '--local', '--upstream'],
                         ['status', '--upstream=1']):
                code, out, err = self.check_entry(*argv)
                self.assertEqual((code, out), (1, ''), argv)
                self.assertTrue(err.startswith('xq-proxy: ' + USAGE + '\n'), err)

    def test_revision_e_local_and_quick_status_never_run_the_upstream_probe(self):
        """2026-12-10 (revision E, item 18): status --local reads this host alone and status --quick is the
        ordinary account's: neither sends a packet, so neither runs the upstream probe that the whole status
        runs here (control), whatever fails."""
        self.probe_result = (False, '10.255.255.254: timed out')
        result, output = self.capture('status')
        self.assertEqual((result, len(self.kernel.handshakes)), (1, 1), output)
        self.assertIn(UPSTREAM_OK, output)
        self.reset()
        self.probe_result = (False, '10.255.255.254: timed out')
        result, output = self.capture('status', local_only=True)
        self.assertEqual(result, 0, output)
        self.g['os'] = Euid(0)
        code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'status', '--local'])
        self.assertEqual((code, err), (0, ''), out)
        self.g['os'] = Euid(1000)
        code, quick, err = self.run_entry(None, argv=['xq-proxyctl', 'status', '--quick'])
        self.assertEqual(code, 0, quick + err)
        for text in (output, out, quick):
            self.assertNotIn(UPSTREAM, text)
        self.assertEqual((self.probes, self.kernel.handshakes, self.syslog.records), ([], [], []))
        self.assertFalse([call for call in self.kernel.calls if call[0] == 'runuser'])

    def test_revision_e_on_runs_the_upstream_probe_when_its_own_status_finds_dns_failing(self):
        """2026-12-10 (revision E, item 18): the status ON ends with is the whole status: a default DNS probe
        that fails there is followed by the upstream probe (STATUS_PROBE_LIMIT, 4 s, at most) and, once it
        answers, the default DNS probe again (4 s at most), and ON's own result and record are as before (1,
        guard retained)."""
        self.probe_result = TIMED_OUT
        self.g['time'] = Clock()
        result, output = self.capture('on')
        self.assertEqual(result, 1, output)
        self.assertEqual(output.splitlines()[-3:], [UPSTREAM_OK + TOOK, RERUN + TIMED_OUT[1], CORE_SUSPECT])
        # ON's own greeting to Karing first (preflight), then the probe past the core.
        self.assertEqual([attempt.get('doh', False) for attempt in self.kernel.handshakes], [False, True])
        self.assertEqual(self.syslog.records[-2:], [
            (syslog.LOG_WARNING, 'default DNS health probe failed: 10.255.255.254: timed out; upstream DoH probe as '
                                 'xq-proxy: ' + UPSTREAM_OK[len(UPSTREAM):] + TOOK + '；默认 DNS 复测：10.255.255.254: timed out'),
            (syslog.LOG_WARNING, 'on completed: health check failed; direct-traffic guard retained; ' + CONTROLLER_ID)])
        self.assertTrue(self.kernel.guard)

    # ---- 2026-12-10 (revision E, item 20 follow-up): a TUN of someone else's, beside a core known stopped

    def test_revision_e_off_status_names_a_tun_of_someone_elses_only_beside_a_core_known_stopped(self):
        """2026-12-10 (revision E, item 20 follow-up): status OFF names a device of the TUN's name as what keeps
        ON from starting only when the core is known to be stopped: not when its state cannot be queried (that
        is named, and nothing is claimed of the device), nor while it is starting or stopping."""
        foreign = ('检查异常：已有名为 xq-tun 的网络接口，而代理核心没有运行：它不是本功能的；xq_proxyon 会因此拒绝启用。'
                   '请先查明是哪个程序创建了它（ip -d link show xq-tun）')
        bus = (1, 'Failed to connect to bus: Host is down')
        cases = (('core state cannot be queried', lambda: setattr(self.kernel, 'core_state_error', bus), False),
                 ('core deactivating',
                  lambda: setattr(self.kernel, 'core_active_state', ('deactivating', 'stop-sigterm')), False),
                 ('core activating',
                  lambda: setattr(self.kernel, 'core_active_state', ('activating', 'auto-restart')), False),
                 ('core inactive', lambda: None, True),
                 ('core failed', lambda: setattr(self.kernel, 'core_active_state', ('failed', 'failed')), True))
        for label, setup, named in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.kernel.foreign_links = ['xq-tun']
                setup()
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertEqual(foreign in output, named, output)


    # ---- 2026-12-10 (revision E, items 5 and 18): after the spec critique

    def default_dns_answers(self, *answers):
        """dns_probe as status calls it: each call takes the next of answers, an (answered, detail) pair, an
        exception it raises, or a function whose answer it gives (a change made while it probes)."""
        answers = iter(answers)
        def probe(timeout=4):
            self.probes.append(timeout)
            answer = next(answers)
            if isinstance(answer, BaseException):
                raise answer
            return answer() if callable(answer) else answer
        self.g['dns_probe'] = probe

    def doh_limits(self):
        """The limit in seconds of each DoH probe run as the core account, as its source sets its deadline."""
        return [int(re.search(r'^deadline = time\.monotonic\(\) \+ (\d+)$', call[7], re.M).group(1))
                for call in self.kernel.calls if call[0] == 'runuser' and 'deadline = ' in call[7]]

    def runuser_bounds(self):
        """The bound run() was given for each command run as the core account (none listed: run()'s default)."""
        return [timeout for call, timeout in self.kernel.timeouts if call[0] == 'runuser']

    def off_not_completed(self):
        """An OFF killed after the core stopped, where the first rule would go: the ON marker gone, the
        block-only guard and every rule of this feature left (traffic blocked, not direct)."""
        self.interrupt_at(('ip','-4','rule','del','pref','18388','iif','lo','ipproto','udp','dport','53','lookup','20260'))
        with self.assertRaises(Interrupted):
            self.capture('off')
        self.assertFalse(self.enabled.exists())
        self.assertTrue(self.kernel.guard)
        self.syslog.records.clear()

    def test_revision_e_fix_no_upstream_probe_after_a_default_dns_probe_that_sent_no_query(self):
        """2026-12-10 (revision E, item 18, after the spec critique): the upstream probe is compared only with a
        default DNS probe that sent a query and got no good answer. One that found no IPv4 server to ask, or
        could not read the resolver, has nothing to be compared with: no runuser, said so, in the one record;
        no verdict, and the exit status is 1 all the same. status --upstream then runs the probe on its own, as
        a first ON's preflight runs it (DOH_LIMIT)."""
        def ipv6_only():
            # resolv.conf rewritten between status' checks of it and the probe: no IPv4 server left to ask.
            self.set_resolver(b'nameserver 2001:db8::53\n')
            return self.original['dns_probe'](timeout=4)
        def no_time():
            # Its time spent before a first server could be asked: no query went out either.
            return self.original['dns_probe'](timeout=0)
        cases = (('no IPv4 server left to ask', ipv6_only, '默认 resolver 没有 IPv4 DNS（IPv6 仍按策略阻断）'),
                 ('no time left to ask a first server', no_time, '默认 DNS 探测超时'),
                 ('resolver not to be read', FileNotFoundError(2, 'No such file or directory'),
                  '[Errno 2] No such file or directory'),
                 ('resolver not to be parsed', ValueError('invalid nameserver line'), 'invalid nameserver line'))
        for label, answer, detail in cases:
            with self.subTest(label):
                self.reset()
                self.default_dns_answers(answer)
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                lines = output.splitlines()
                failed = lines.index('配置完整，但默认 DNS 探测失败；请检查上游和服务日志。')
                self.assertEqual(lines[failed - 1:], ['默认 DNS 连通性：' + detail, lines[failed], NOT_COMPARED])
                self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: ' + detail
                                                        + '; upstream DoH probe as xq-proxy: ' + NOT_COMPARED[len(UPSTREAM):])])
                self.assertFalse([call for call in self.kernel.calls if call[0] == 'runuser'])
                self.assertEqual((self.probes, self.kernel.handshakes, self.mutations()), ([4], [], []))
        with self.subTest('asked for with --upstream: on its own, as a first ON\'s preflight'):
            self.reset()
            self.g['time'] = Clock()
            self.default_dns_answers(ipv6_only)
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-2:], [NOT_COMPARED, UPSTREAM_OK + TOOK])
            self.assertNotIn('判断：', output)
            self.assertEqual((self.probes, self.doh_limits(), self.runuser_bounds()), ([4], [8], [18]))

    def test_revision_e_fix_an_upstream_slower_than_the_default_dns_budget_is_no_verdict_on_the_core(self):
        """2026-12-10 (revision E, item 18, after the spec critique): status' upstream probe has the default DNS
        probe's budget (STATUS_PROBE_LIMIT, 4 s; run() 10 s more): an upstream that answers only after 5 s fails
        there, at the stage it was in, with the seconds it took, and the core is not blamed. A first ON's
        preflight keeps DOH_LIMIT (8 s) and run()'s own bound: the same upstream passes it."""
        def slow_upstream():
            clock = Clock()
            def slow(query):
                clock.now += 5
                answer = query[:2] + struct.pack('!HHHHH', 0x8180, 1, 1, 0, 0) + query[12:]
                answer += b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x01\x2c\x00\x04\x60\x07\x80\xc6'
                return b'HTTP/1.1 200 OK\r\nContent-Type: application/dns-message\r\n\r\n' + answer
            self.g['time'] = clock
            vars(self.kernel).update(probe_clock=clock, doh_reply=slow)
        slow_upstream()
        self.probe_result = TIMED_OUT
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        lines = output.splitlines()
        failed = lines.index('配置完整，但默认 DNS 探测失败；请检查上游和服务日志。')
        self.assertEqual(lines[failed + 1:], [
            UPSTREAM + '经 Karing 向 cloudflare-dns.com（1.1.1.1:443） 的 DoH 查询没有得到应答：TimeoutError: timed out'
            '（用时 5.0 秒）',
            '判断：经 Karing 连上了 DoH 服务器，但没有得到 DNS 应答：故障多半在节点或 DoH 服务' + NOT_THE_CORE])
        self.assertNotIn('故障多半在 WSL 内', output)
        self.assertEqual((self.probes, self.doh_limits(), self.runuser_bounds()), ([4], [4], [14]))
        # The same upstream, for a first ON from a clean OFF: within the preflight's 8 s.
        self.reset()
        self.make_off()
        slow_upstream()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual((self.doh_limits(), self.runuser_bounds()), ([8], []))
        self.assertNotIn(UPSTREAM, output)

    def test_revision_e_fix_a_default_dns_that_answers_when_probed_again_is_no_verdict_on_the_core(self):
        """2026-12-10 (revision E, items 5 and 18, after the spec critique): the upstream answered, and the
        default DNS probed once more (within the same 4 s) answers now: the first query most likely timed out
        on a slow upstream or a core just started. No verdict on the core; the exit status stays 1 (the first
        probe failed), check says 1, and the one record carries both default DNS probes. A first ON, whose
        core has just started and is slow on its first DoH, ends so too."""
        recovered = [UPSTREAM_OK + TOOK, RERUN + PROBE_OK[1], RECOVERED]
        record = (syslog.LOG_WARNING, 'default DNS health probe failed: 10.255.255.254: timed out; upstream DoH probe '
                  'as xq-proxy: ' + UPSTREAM_OK[len(UPSTREAM):] + TOOK + '；默认 DNS 复测：' + PROBE_OK[1])
        for label in ('status', 'check', 'a first ON'):
            with self.subTest(label):
                self.reset()
                if label == 'a first ON':
                    self.make_off()
                self.g['time'] = Clock()
                self.default_dns_answers(TIMED_OUT, PROBE_OK)
                if label == 'check':
                    result, output, err = self.check_entry()
                    self.assertEqual(err, '')
                    self.assertEqual(self.verdict(output), [CHECK_BLOCKED_LINE])
                    output = output[:output.index('检查结果：')]
                else:
                    result, output = self.capture('on' if label == 'a first ON' else 'status')
                self.assertEqual(result, 1, output)
                self.assertEqual(output.splitlines()[-3:], recovered)
                self.assertNotIn('故障多半在 WSL 内', output)
                self.assertEqual(self.probes, [4, 4])
                self.assertIn(record, self.syslog.records)

    def test_revision_e_fix_no_verdict_on_a_core_that_was_not_one_process_through_the_probes(self):
        """2026-12-10 (revision E, item 18, after the spec critique): the fault is put in the core only for one
        active as the same process (MainPID) before the first default DNS probe and after the second. A core
        restarted or stopped in between, or one whose state cannot be read before or after, gets no verdict:
        said, with xq_proxystatus again later. Nor does a default DNS probed again that sent no query."""
        bus = (1, 'Failed to connect to bus: Host is down')
        unverified = '判断：无法核实探测期间代理核心是否退出或重启（{}），无法判断；稍后执行 xq_proxystatus 复查'
        def no_main_pid():
            run = self.kernel.run
            def shown(args, **kwargs):
                result = run(args, **kwargs)
                if tuple(args[1:]) == QUICK_CORE_SHOW[1:]:
                    result.stdout = ''.join(line + '\n' for line in result.stdout.splitlines()
                                            if not line.startswith('MainPID='))
                return result
            self.g['run'] = shown
        restarted = '判断：探测期间代理核心退出或重启了（MainPID 4242 → 4243），无法判断；稍后执行 xq_proxystatus 复查'
        def restart():
            self.kernel.main_pid = str(int(self.kernel.main_pid) + 1)
        def stop():
            self.kernel.core = False
        def unreadable(first):
            shows = []
            def answer(args, data):
                if args == QUICK_CORE_SHOW:
                    shows.append(args)
                    self.kernel.core_state_error = bus if (len(shows) == 1) == first else None
            self.kernel.on_call = answer
        cases = (('restarted during the first default DNS probe', 'first', restart, restarted),
                 ('restarted while the default DNS is probed again', 'rerun', restart, restarted),
                 ('restarted during the upstream probe', 'handshake', restart, restarted),
                 ('stopped while the default DNS is probed again', 'rerun', stop,
                  '判断：探测期间代理核心退出或重启了（MainPID 4242 → 0（inactive）），无法判断；稍后执行 xq_proxystatus 复查'),
                 ('its state not to be read before', 'before', lambda: unreadable(True),
                  '判断：无法核实探测期间代理核心是否退出或重启（无法查询 xq-proxy.service：Failed to connect to bus: '
                  'Host is down），无法判断；稍后执行 xq_proxystatus 复查'),
                 ('its state not to be read after', 'before', lambda: unreadable(False),
                  '判断：无法核实探测期间代理核心是否退出或重启（无法查询 xq-proxy.service：Failed to connect to bus: '
                  'Host is down），无法判断；稍后执行 xq_proxystatus 复查'),
                 ('its MainPID not shown', 'before', no_main_pid,
                  unverified.format('systemctl show xq-proxy.service 缺少 ActiveState 或 MainPID')))
        for label, when, change, verdict in cases:
            with self.subTest(label):
                self.reset()
                self.g['time'] = Clock()
                if when == 'first':
                    # The core read before this probe, as the likeliest cause of its failure: crashed, and
                    # restarted by systemd while it ran.
                    self.default_dns_answers(lambda: (change(), TIMED_OUT)[1], TIMED_OUT)
                elif when == 'rerun':
                    self.default_dns_answers(TIMED_OUT, lambda: (change(), TIMED_OUT)[1])
                else:
                    self.probe_result = TIMED_OUT
                    if when == 'handshake':
                        self.kernel.on_handshake = change
                    else:
                        change()
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertEqual(output.splitlines()[-3:], [UPSTREAM_OK + TOOK, RERUN + TIMED_OUT[1], verdict])
                self.assertNotIn('故障多半在 WSL 内', output)
                self.assertEqual(self.mutations(), [])
        with self.subTest('the default DNS probed again sends no query'):
            self.reset()
            self.g['time'] = Clock()
            self.default_dns_answers(TIMED_OUT, FileNotFoundError(2, 'No such file or directory'))
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-3:], [UPSTREAM_OK + TOOK, RERUN + '[Errno 2] No such file or directory',
                                                        '判断：默认 DNS 复测没有发出查询，无法对照；稍后执行 xq_proxystatus 复查'])
        with self.subTest('a core seen the same, but not running as one'):
            # States status never probes in (it names them first), as core_verdict() judges them all the same.
            for same in (('deactivating', '4242'), ('active', '0')):
                self.assertTrue(self.g['core_verdict'](1.0, (same, None), (same, None)).startswith(
                    '探测期间代理核心退出或重启了（MainPID '), same)
            self.assertTrue(self.g['core_verdict'](1.0, (('active', '4242'), None), (('active', '4242'), None)).startswith(
                '绕过核心、经 Karing 的同一 DoH 查询正常（用时 1.0 秒）'))

    def test_revision_e_fix_an_upstream_probe_that_did_not_run_to_its_end_tells_nothing_of_the_upstream(self):
        """2026-12-10 (revision E, item 18, after the spec critique): run() bounds status' probe at its limit and
        10 s more (14 s after a failed default DNS probe, 18 s for status --upstream on its own), never at its
        default 35 s; a first ON's preflight keeps run()'s own bound. A probe that does not end in time, cannot
        be started, or ends in an exit status of no stage (runuser, the interpreter) tells nothing of the
        upstream: said so, with no verdict, and status --upstream fails."""
        def stuck():
            run = self.kernel.run
            def bounded(args, **kwargs):
                if args[0] == '/usr/sbin/runuser':
                    raise RuntimeError(' '.join(args) + f'：{kwargs.get("timeout", 35)} 秒内没有完成')
                return run(args, **kwargs)
            self.g['run'] = bounded
        def not_started():
            run = self.kernel.run
            def missing(args, **kwargs):
                if args[0] == '/usr/sbin/runuser':
                    raise FileNotFoundError(2, 'No such file or directory', '/usr/sbin/runuser')
                return run(args, **kwargs)
            self.g['run'] = missing
        failed = '以 xq-proxy 身份运行探测失败（'
        traceback_text = 'Traceback (most recent call last):\n  File "<string>", line 1\nSyntaxError: invalid syntax\n'
        cases = (('run() gives up on it', stuck, (failed + '14 秒内没有完成）', failed + '18 秒内没有完成）')),
                 ('runuser cannot be started', not_started,
                  (failed + "[Errno 2] No such file or directory: '/usr/sbin/runuser'）",) * 2),
                 ('runuser refuses', lambda: setattr(self.kernel, 'runuser_error',
                                                     (1, 'runuser: cannot set groups: Operation not permitted\n')),
                  ('无法以 xq-proxy 身份执行 Karing 握手检查：runuser: cannot set groups: Operation not permitted',) * 2),
                 ('the interpreter fails', lambda: setattr(self.kernel, 'runuser_error', (1, traceback_text)),
                  ('无法以 xq-proxy 身份执行 Karing 握手检查：Traceback (most recent call last): |   File "<string>", '
                   'line 1 | SyntaxError: invalid syntax',) * 2),
                 ('an exit status of no stage', lambda: setattr(self.kernel, 'runuser_error', (2, '')),
                  ('无法以 xq-proxy 身份执行 Karing 握手检查：exit 2',) * 2))
        for label, setup, (after_failure, on_its_own) in cases:
            with self.subTest(label, when='after a failed default DNS probe'):
                self.reset()
                setup()
                self.probe_result = TIMED_OUT
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertEqual(output.splitlines()[-1], UPSTREAM + after_failure + UNTOLD)
                self.assertNotIn('判断：', output)
                self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: 10.255.255.254: '
                                                        'timed out; upstream DoH probe as xq-proxy: ' + after_failure + UNTOLD)])
            with self.subTest(label, when='status --upstream'):
                self.reset()
                setup()
                result, output = self.capture('status', upstream=True)
                self.assertEqual(result, 1, output)
                self.assertEqual(output.splitlines()[-2:], ['默认 DNS 连通性：' + PROBE_OK[1], UPSTREAM + on_its_own + UNTOLD])
                self.assertNotIn('判断：', output)
        with self.subTest('the bounds run() is given'):
            def given():
                # What run() is called with for a probe as the core account: its arguments past the command.
                calls, run = [], self.kernel.run
                def recorded(args, **kwargs):
                    if args[0] == '/usr/sbin/runuser':
                        calls.append(kwargs)
                    return run(args, **kwargs)
                self.g['run'] = recorded
                return calls
            self.reset()
            calls = given()
            self.probe_result = TIMED_OUT
            self.capture('status')
            self.assertEqual((self.doh_limits(), self.runuser_bounds(), calls), ([4], [14], [{'check': False, 'timeout': 14}]))
            self.reset()
            calls = given()
            self.capture('status', upstream=True)
            self.assertEqual((self.doh_limits(), self.runuser_bounds(), calls), ([8], [18], [{'check': False, 'timeout': 18}]))
            # A first ON's preflight: run()'s own bound, as before.
            self.reset()
            self.make_off()
            calls = given()
            self.assertEqual(self.capture('on')[0], 0)
            self.assertEqual((self.doh_limits(), self.runuser_bounds(), calls), ([8], [], [{'check': False}]))

    def test_revision_e_fix_status_upstream_never_probes_past_rules_of_this_feature_it_cannot_vouch_for(self):
        """2026-12-10 (revision E, item 18, after the spec critique): this feature's own rules must not be what
        stops the probe. ON, it runs past a guard verified as the one on record, or none at all; OFF, only
        with no guard of this feature loaded. Otherwise no runuser: said so, and status --upstream fails."""
        unverified = UPSTREAM + '未探测：本机防直连规则未经核实，探测可能被它拦下'
        left = UPSTREAM + '未探测：OFF 状态仍加载着防直连规则或无法核实，探测可能被它拦下'
        failure = (1, 'netlink: Error: cache initialization failed: Operation not permitted')
        def off_unlisted():
            self.make_off()
            self.kernel.tables_error = failure
        cases = (('ON, the guard\'s output chain flushed', lambda: self.lose_guard('chain flushed'), unverified),
                 ('ON, nft cannot list its tables', lambda: setattr(self.kernel, 'tables_error', failure), unverified),
                 ('OFF, the guard of an OFF that did not complete', self.off_not_completed, left),
                 ('OFF, nft cannot list its tables', off_unlisted, left))
        for label, setup, said in cases:
            with self.subTest(label):
                self.reset()
                setup()
                self.kernel.calls.clear()
                result, output = self.capture('status', upstream=True)
                self.assertEqual(result, 1, output)
                self.assertEqual(output.splitlines()[-1], said)
                self.assertFalse([call for call in self.kernel.calls if call[0] == 'runuser'])
                self.assertEqual((self.kernel.handshakes, self.syslog.records), ([], []))
        with self.subTest('ON, the guard table gone: nothing of this feature in the way'):
            self.reset()
            self.g['time'] = Clock()
            self.lose_guard('table deleted')
            result, output = self.capture('status', upstream=True)
            self.assertEqual(result, 1, output)
            self.assertEqual(output.splitlines()[-1], UPSTREAM_OK + TOOK)

    def test_revision_e_fix_check_never_calls_an_off_that_did_not_complete_direct_by_design(self):
        """2026-12-10 (revision E, item 5, after the spec critique): an OFF stopped after the core (the ON marker
        gone, the block-only guard and the rules left: traffic blocked, not direct) is 3 with the line that
        points at what status listed, never the clean OFF's; an OFF as the installer leaves it is the clean
        one. Neither sends a packet or changes anything."""
        self.off_not_completed()
        self.kernel.calls.clear()
        before = self.switch_state()
        code, out, err = self.check_entry()
        self.assertEqual((code, err), (3, ''), out)
        self.assertIn('代理状态：OFF，但存在残留配置', out)
        self.assertIn('建议执行：xq_proxyoff 清理残留配置', out)
        self.assertEqual(self.verdict(out), [CHECK_OFF_LISTED])
        self.assertNotIn(CHECK_OFF_CLEAN, out)
        self.assertEqual((self.probes, self.kernel.handshakes, self.mutations(), self.syslog.records), ([], [], [], []))
        self.assertEqual(self.switch_state(), before)
        with self.subTest('as the installer leaves it'):
            self.reset()
            self.fresh_install()
            code, out, err = self.check_entry()
            self.assertEqual((code, err), (3, ''), out)
            self.assertEqual(self.verdict(out), [CHECK_OFF_CLEAN])
            self.assertEqual((self.probes, self.kernel.handshakes, self.mutations()), ([], [], []))

    def test_revision_e_fix_check_goes_by_what_status_itself_read(self):
        """2026-12-10 (revision E, item 5, after the spec critique): check goes by what status read, never by a
        read of its own. The ON marker removed after check started, before status read it: status' OFF, 3, by
        what it listed (never 0, nor a verdict on a guard status did not judge as ON's). Whatever status
        returns: 0 only where it read ON and the guard 'full'; where it read OFF, 3; where it said neither, 2."""
        real = self.g['status']
        def marker_gone(outcome=None, **kwargs):
            self.enabled.unlink()
            return real(outcome, **kwargs)
        self.g['status'] = marker_gone
        code, out, err = self.check_entry()
        self.assertEqual((code, err), (3, ''), out)
        self.assertIn('代理状态：OFF，但存在残留配置', out)
        self.assertEqual(self.verdict(out), [CHECK_OFF_LISTED])
        rows = ((None, 'full', 0, [CHECK_UNVERIFIED_LINE, FIND_OUT]),
                (None, None, 1, [CHECK_UNVERIFIED_LINE, FIND_OUT]),
                (None, 'missing', 1, [CHECK_UNVERIFIED_LINE, FIND_OUT]),
                (False, 'full', 0, [CHECK_OFF_CLEAN]),
                (False, None, 0, [CHECK_OFF_CLEAN]),
                (False, None, 1, [CHECK_OFF_LISTED]),
                (True, None, 0, [CHECK_UNVERIFIED_LINE, FIND_OUT]),
                (True, 'full', 0, [CHECK_HEALTHY_LINE]))
        for enabled, condition, result, verdict in rows:
            with self.subTest(enabled=enabled, condition=condition, status=result):
                self.reset()
                def status(outcome=None, **kwargs):
                    outcome.update(condition=condition, recovery=False)
                    if enabled is not None:
                        outcome['enabled'] = enabled
                    return result
                self.g['status'] = status
                code, out = self.capture('check')
                self.assertEqual(self.verdict(out), verdict)
                self.assertEqual(code, int(verdict[0][len('检查结果：')]))

    def test_revision_e_fix_check_says_2_for_a_guard_that_changed_while_it_checked(self):
        """2026-12-10 (revision E, item 5, after the spec critique): the guard status found verified is found so
        once more before 0 or 1. Deleted, flushed or reloaded meanwhile, or not to be listed or read again:
        2, never 0 or 1, with what mends it and to check again."""
        failure = (1, 'netlink: Error: cache initialization failed: Operation not permitted')
        def right_before_the_probe(change):
            # After the last command status runs before its default DNS probe.
            def hook(args, data):
                if args == QUICK_CORE_SHOW:
                    self.kernel.after_call = None
                    change()
            self.kernel.after_call = hook
        def reloaded():
            # Someone else's nft -f of the table: the same rules and one more, as loaded, not on record.
            self.kernel.table = self.kernel.table.replace('        oifname "lo" counter accept\n',
                                                          '        oifname "lo" counter accept\n'
                                                          '        meta l4proto icmp counter accept\n', 1)
        def during_upstream(change):
            self.probe_result = TIMED_OUT
            self.kernel.on_handshake = change
        cases = (('table deleted right before the default DNS probe',
                  lambda: right_before_the_probe(lambda: self.lose_guard('table deleted'))),
                 ('output chain flushed during the default DNS probe',
                  lambda: self.default_dns_answers(lambda: (self.lose_guard('chain flushed'), PROBE_OK)[1])),
                 ('the table reloaded by someone else', lambda: right_before_the_probe(reloaded)),
                 ('nft cannot list its tables any more',
                  lambda: self.default_dns_answers(lambda: (setattr(self.kernel, 'tables_error', failure), PROBE_OK)[1])),
                 ('the record not to be read any more',
                  lambda: self.default_dns_answers(lambda: (self.statefile.write_text('{"phase": "act'), PROBE_OK)[1])),
                 ('table deleted during the upstream probe, the default DNS failing',
                  lambda: during_upstream(lambda: self.lose_guard('table deleted'))))
        for label, setup in cases:
            with self.subTest(label):
                self.reset()
                self.g['time'] = Clock()
                setup()
                code, out, err = self.check_entry()
                self.assertEqual((code, err), (2, ''), out)
                self.assertEqual(self.verdict(out), [CHECK_CHANGED_LINE, RELOAD_AND_CHECK])
                self.assertEqual(self.mutations(), [])

    def test_revision_e_fix_every_check_ends_with_its_result_line(self):
        """2026-12-10 (revision E, item 5, after the spec critique): whatever check ends in, its own lines on
        stdout end it, from its result on: '检查结果：N（…）' with N its exit status, the only such line, then
        what it means and what mends it, if anything. A check that reaches no verdict ends with its result
        line: every way it can fail (an ordinary account, another namespace, arguments it does not take, an
        error on the way, a state record without a field); stderr says the failure in full. So does a
        check skipped."""
        def core_stopped():
            self.kernel.core = False
            self.kernel.tun_gone()
        def other_namespace():
            other = self.host/'other-net'
            other.write_text('')
            (self.host/'self-net').unlink()
            (self.host/'self-net').symlink_to(other)
        def failing(exc):
            def raising(*args, **kwargs):
                raise exc
            self.g['configuration_issues'] = raising
        configuration_issues = self.g['configuration_issues']
        unfinished = '检查结果：2（未能完成检查：'
        cases = (('healthy ON', None, ('check',), '检查结果：0（'),
                 ('ON, the core stopped', core_stopped, ('check',), '检查结果：1（'),
                 ('ON, the guard flushed', lambda: self.lose_guard('chain flushed'), ('check',), '检查结果：2（'),
                 ('clean OFF', self.make_off, ('check',), '检查结果：3（'),
                 ('another namespace', other_namespace, ('check',), unfinished + '当前不在宿主（PID 1）的网络命名空间中'),
                 ('arguments it does not take', None, ('check', 'now'), unfinished + '参数不对'),
                 ('an error on the way', lambda: failing(RuntimeError('simulated failure')), ('check',),
                  unfinished + 'simulated failure；'),
                 ('a state record without a field', lambda: failing(KeyError('uid')), ('check',),
                  unfinished + '状态记录 '))
        for label, setup, argv, start in cases:
            with self.subTest(label):
                self.reset()
                self.g['configuration_issues'] = configuration_issues
                if setup:
                    setup()
                code, out, err = self.check_entry(*argv)
                result, *rest = self.verdict(out)
                self.assertTrue(result.startswith(start) and result.endswith('）'), out + err)
                self.assertEqual(code, int(result[len('检查结果：')]), out + err)
                self.assertTrue(all(line.startswith(('说明：', '处理：')) for line in rest), rest)
                if start.startswith(unfinished):
                    self.assertEqual(rest, [])
                    self.assertTrue(result.endswith('；不能确认没有直连）') and len(result) <= 120, result)
                    self.assertTrue(err.startswith('xq-proxy: '), err)
        self.g['configuration_issues'] = configuration_issues
        with self.subTest('an ordinary account'):
            self.reset()
            self.g['os'] = Euid(1000)
            code, out, err = self.run_entry(None, argv=['xq-proxyctl', 'check'])
            self.assertEqual((code, out, err), (2, unfinished + '需要 root 权限，请用 sudo 执行；不能确认没有直连）\n',
                                                'xq-proxy: ' + NEED_ROOT + '\n'))
        with self.subTest('skipped: another controller holds the lock'):
            self.reset()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.as_root('status'), 0)
            with open(self.lock_dir/'lock', 'rb') as other:
                fcntl.flock(other, fcntl.LOCK_EX)
                code, out, err = self.check_entry()
            self.assertEqual((code, out, err), (4, CHECK_BUSY + '\n', ''))

    def test_revision_e_fix_check_that_fails_gives_no_hint_written_for_a_failed_on_or_off(self):
        """2026-12-10 (revision E, item 5, after the spec critique): the hint after a failure says what an ON or
        OFF that failed left (the network not reverted, the guard missing, an OFF to finish). check changes
        nothing, and gives none: on stderr the message alone, recorded as before, then its result line.
        status, failing the same way, still gives it."""
        missing = ('防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连。'
                   '请执行 sudo xq-proxyctl on 重建，或执行 sudo xq-proxyctl off 恢复原网络。')
        originals = {name: self.g[name] for name in ('configuration_issues', 'zone_issues')}
        def raising(*args, **kwargs):
            raise RuntimeError('simulated failure')
        cases = (('ON, its guard loaded', None, 'configuration_issues', OFF_HINT),
                 ('ON, its guard table gone', lambda: self.lose_guard('table deleted'), 'configuration_issues', missing),
                 ('an OFF that did not complete', self.off_not_completed, 'zone_issues', INCOMPLETE_OFF))
        for label, setup, broken, hint in cases:
            for command in ('check', 'status'):
                with self.subTest(label, command=command):
                    self.reset()
                    self.g.update(originals)
                    if setup:
                        setup()
                    self.g[broken] = raising
                    code, out, err = self.check_entry(command)
                    if command == 'check':
                        self.assertEqual((code, err), (2, 'xq-proxy: simulated failure\n'), out)
                        self.assertEqual(out.splitlines()[-1], CHECK_UNFINISHED.format('simulated failure'))
                    else:
                        self.assertEqual((code, err), (1, 'xq-proxy: simulated failure\n' + hint + '\n'), out)
                    self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: simulated failure')])

if __name__ == '__main__':
    unittest.main(verbosity=2)
