#!/usr/bin/env python3
"""Offline regression tests. No commands, sockets or network changes."""

import ipaddress
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import policy


TUN = 'test-tun'
ADDRESS = '172.31.255.1/30'
UPSTREAM = '192.168.5.34'
DIRECT = ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '224.0.0.0/24']
GUARD = {'type': '7', 'dst': 'default', 'table': '2022', 'metric': 32767, 'flags': []}
ACTIVE_ROUTE = {'dst': 'default', 'dev': TUN, 'table': '2022', 'scope': '253', 'metric': 10, 'flags': []}


def rule(priority, table, destination=None):
    item = {'priority': priority, 'src': 'all', 'table': table}
    if destination:
        prefix = ipaddress.IPv4Network(destination)
        item.update(dst=str(prefix.network_address), dstlen=prefix.prefixlen)
    return item


def tun_link(flags, *addresses):
    info = [{'family': 'inet', 'local': ip, 'prefixlen': int(length)}
            for ip, length in (address.split('/') for address in addresses)]
    return {'ifname': TUN, 'operstate': 'UNKNOWN', 'addr_info': info, 'flags': flags}


class PolicyTests(unittest.TestCase):
    def plan(self, rules=(), routes=(), links=(), upstream=UPSTREAM):
        return policy.plan(rules, routes, links, TUN, ADDRESS, upstream, DIRECT)

    def test_exact_address_and_admin_up(self):
        self.assertFalse(policy.ready([], TUN, ADDRESS))
        for flags, addresses in [(['LOWER_UP'], [ADDRESS]), (['UP'], []),
                                 (['UP'], ['172.31.255.1/32']), (['UP'], [ADDRESS, '10.0.0.1/32'])]:
            with self.subTest(flags=flags, addresses=addresses):
                self.assertFalse(policy.ready([tun_link(flags, *addresses)], TUN, ADDRESS))
        self.assertTrue(policy.ready([tun_link(['UP', 'NO-CARRIER'], ADDRESS)], TUN, ADDRESS))

    def test_legacy_migration_keeps_guard_ahead_of_changes(self):
        old = [rule(100, '254', '192.168.5.0/24'), rule(101, '254', '172.17.0.0/16')]
        commands = self.plan(old)
        self.assertEqual(commands[0], ['-4', 'route', 'add', 'unreachable', 'default',
                                       'table', '2022', 'metric', '32767'])
        self.assertEqual(commands[1], ['-4', 'rule', 'add', 'priority', '110', 'lookup', '2022'])
        for priority, older, newer in [('100', '192.168.5.0/24', DIRECT[0]),
                                       ('101', '172.17.0.0/16', DIRECT[1])]:
            delete = ['-4', 'rule', 'del', 'priority', priority, 'to', older, 'lookup', 'main']
            add = ['-4', 'rule', 'add', 'priority', priority, 'to', newer, 'lookup', 'main']
            self.assertLess(commands.index(delete), commands.index(add))

    def test_rerun_preserves_owned_numeric_iproute2_state(self):
        rules = [rule(0, '255'), rule(110, '2022'), rule(32766, '254'), rule(32767, '253')]
        rules.extend(rule(100 + index, '254', cidr) for index, cidr in enumerate(DIRECT))
        for routes in [[GUARD], [GUARD, ACTIVE_ROUTE]]:
            with self.subTest(routes=routes):
                self.assertEqual(self.plan(rules, routes), [])
        with self.assertRaises(ValueError):
            self.plan(rules, [GUARD, ACTIVE_ROUTE], [tun_link(['UP'], ADDRESS)])

    def test_ambiguous_routes_and_rules_are_refused(self):
        for route in [dict(ACTIVE_ROUTE, dev='other'), dict(ACTIVE_ROUTE, metric=11),
                      dict(GUARD, type='6'), dict(GUARD, protocol='99')]:
            with self.subTest(route=route), self.assertRaises(ValueError):
                self.plan(routes=[route])
        for other in [rule(100, '254', '198.51.100.0/24'), rule(111, '2022'),
                      dict(rule(110, '2022'), fwmark='0x55')]:
            with self.subTest(rule=other), self.assertRaises(ValueError):
                self.plan(rules=[other])

    def test_subnet_overlap(self):
        other = tun_link(['UP'], '172.31.255.2/24')
        other['ifname'] = 'docker0'
        with self.assertRaises(ValueError):
            self.plan(links=[other])
        with self.assertRaises(ValueError):
            self.plan(routes=[{'dst': '172.31.255.2/32', 'dev': 'other'}])
        with self.assertRaises(ValueError):
            self.plan(upstream='172.31.255.2')

    def test_non_lan_proxy_has_host_only_exception(self):
        commands = self.plan(upstream='203.0.113.8')
        self.assertIn(['-4', 'rule', 'add', 'priority', '99', 'to', '203.0.113.8/32',
                       'lookup', 'main'], commands)


if __name__ == '__main__':
    unittest.main()
