#!/usr/bin/env python3
"""Offline regression tests. No commands, sockets or network changes."""

import contextlib
import io
import ipaddress
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
import policy


TUN = 'test-tun'
ADDRESS = '172.31.255.1/30'
UPSTREAM = '192.168.5.34'
PUBLIC = '203.0.113.8'          # an upstream outside the direct ranges, and another one
OTHER = '198.51.100.9'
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


def intact_rules(upstream=UPSTREAM):
    rules = [rule(0, '255'), rule(110, '2022'), rule(32766, '254'), rule(32767, '253')]
    rules.extend(rule(100 + index, '254', cidr) for index, cidr in enumerate(DIRECT))
    if upstream in (PUBLIC, OTHER):
        rules.append(rule(99, '254', f'{upstream}/32'))
    return rules


def apply(commands, rules, routes):
    """What these ip commands leave behind, in the shape of ip -j -N."""
    rules, routes = list(rules), list(routes)
    for family, kind, action, *words in commands:
        assert family == '-4'
        if kind == 'route':
            assert (action, words) == ('add', ['unreachable', 'default', 'table', '2022', 'metric', '32767'])
            assert GUARD not in routes, 'the kernel refuses a second guard'
            routes.append(GUARD)
            continue
        options = dict(zip(words[::2], words[1::2]))
        item = rule(int(options['priority']), {'main': '254'}.get(options['lookup'], options['lookup']),
                    options.get('to'))
        rules.append(item) if action == 'add' else rules.remove(item)
    return rules, routes


class PolicyTests(unittest.TestCase):
    def plan(self, rules=(), routes=(), upstream=UPSTREAM, tun=TUN):
        return policy.plan(rules, routes, tun, upstream, DIRECT)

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

    def test_ambiguous_routes_and_rules_are_refused(self):
        for route in [dict(ACTIVE_ROUTE, dev='other'), dict(ACTIVE_ROUTE, metric=11),
                      dict(GUARD, type='6'), dict(GUARD, protocol='99'), dict(GUARD, metric=5)]:
            with self.subTest(route=route), self.assertRaises(ValueError):
                self.plan(routes=[route])
        for twice in (rule(110, '2022'), rule(100, '254', DIRECT[0])):
            with self.subTest(twice=twice), self.assertRaises(ValueError):
                self.plan(rules=[twice, dict(twice)])
        for other in [rule(100, '254', '198.51.100.0/24'), rule(111, '2022'),
                      dict(rule(110, '2022'), fwmark='0x55'),
                      # Close to the exception for an upstream, but nothing this deployment writes.
                      rule(99, '254', '203.0.113.0/24'), rule(99, '254'), rule(99, '2022', f'{OTHER}/32'),
                      rule(98, '254', f'{OTHER}/32'), dict(rule(99, '254', f'{OTHER}/32'), fwmark='0x1')]:
            for upstream, tun in ((UPSTREAM, TUN), (PUBLIC, TUN), (None, None)):
                with self.subTest(rule=other, upstream=upstream), self.assertRaises(ValueError):
                    self.plan(rules=[other], upstream=upstream, tun=tun)

    def test_a_tun_route_needs_a_known_tun(self):
        nameless = {key: value for key, value in ACTIVE_ROUTE.items() if key != 'dev'}
        for route in (ACTIVE_ROUTE, nameless):
            with self.subTest(route=route), self.assertRaises(ValueError):
                self.plan(routes=[route], upstream=None, tun=None)

    def test_non_lan_proxy_has_host_only_exception(self):
        commands = self.plan(upstream=PUBLIC)
        self.assertIn(['-4', 'rule', 'add', 'priority', '99', 'to', f'{PUBLIC}/32',
                       'lookup', 'main'], commands)

    def test_prepare_interrupted_anywhere_is_completed_by_the_next_run(self):
        old = [rule(100, '254', '192.168.5.0/24'), rule(101, '254', '172.17.0.0/16')]
        # What is there before, the upstream of the run that is interrupted, and that of the next one.
        for name, start, first in (('new', [], UPSTREAM), ('new', [], PUBLIC), ('new', [], None),
                                   ('old', old, UPSTREAM), ('old', old, PUBLIC), ('old', old, None),
                                   ('public', intact_rules(OTHER), PUBLIC), ('public', intact_rules(OTHER), None),
                                   ('public', intact_rules(OTHER), UPSTREAM), ('lan', intact_rules(), PUBLIC),
                                   ('none', intact_rules(None), OTHER)):
            before = [GUARD] if rule(110, '2022') in start else []
            commands = self.plan(start, before, upstream=first, tun=first and TUN)
            for done in range(len(commands) + 1):
                for upstream in (UPSTREAM, PUBLIC, OTHER, None):
                    with self.subTest(start=name, first=first, done=done, then=upstream):
                        rules, routes = apply(commands[:done], start, before)
                        # Public traffic is sent to the table only while the guard is in it.
                        if rule(110, '2022') in rules:
                            self.assertIn(GUARD, routes)
                        tun = upstream and TUN
                        rest = self.plan(rules, routes, upstream=upstream, tun=tun)
                        rules, routes = apply(rest, rules, routes)
                        self.assertEqual(policy.audit(rules, routes, tun, upstream, DIRECT, forwarding=False), [])
                        self.assertEqual([item['dst'] for item in rules if item['priority'] == 99],
                                         [upstream] if upstream in (PUBLIC, OTHER) else [])

    def test_changing_the_upstream_never_lets_public_traffic_out(self):
        # Rule 110 and the guard are in force at every step; only the one exception changes.
        for old, new in ((OTHER, PUBLIC), (OTHER, UPSTREAM), (UPSTREAM, PUBLIC), (OTHER, None), (None, PUBLIC)):
            with self.subTest(old=old, new=new):
                commands = self.plan(intact_rules(old), [GUARD], upstream=new, tun=new and TUN)
                self.assertTrue(all(command[:5] == ['-4', 'rule', command[2], 'priority', '99'] for command in commands))
                self.assertEqual([command[2] for command in commands],
                                 ['del'] * (old in (PUBLIC, OTHER)) + ['add'] * (new in (PUBLIC, OTHER)))

    def test_shipped_ranges_fit_the_rule_slots(self):
        self.assertEqual(list(policy.DIRECT_CIDRS), DIRECT)
        self.assertEqual(len(policy.desired_rules(UPSTREAM, DIRECT)), len(DIRECT) + 1)
        with self.assertRaises(ValueError):
            policy.desired_rules(UPSTREAM, [f'10.{n}.0.0/16' for n in range(11)])

    def test_audit_needs_every_object(self):
        for upstream in (UPSTREAM, PUBLIC):
            rules, routes = intact_rules(upstream), [GUARD, ACTIVE_ROUTE, {'dst': 'default', 'dev': 'eth0'}]
            self.assertEqual(policy.audit(rules, routes, TUN, upstream, DIRECT), [])
            for lost in rules:
                if lost['priority'] in (0, 32766, 32767):
                    continue
                with self.subTest(lost=lost):
                    left = [item for item in rules if item is not lost]
                    self.assertTrue(policy.audit(left, routes, TUN, upstream, DIRECT))
            for lost, needed in ((GUARD, True), (ACTIVE_ROUTE, False)):
                with self.subTest(lost=lost):
                    left = [item for item in routes if item is not lost]
                    self.assertTrue(policy.audit(rules, left, TUN, upstream, DIRECT))
                    # Before the core is up, only the route through it may be missing.
                    self.assertEqual(bool(policy.audit(rules, left, TUN, upstream, DIRECT, forwarding=False)), needed)
        # An exception that is left from another upstream is one too many.
        self.assertTrue(policy.audit(intact_rules(OTHER), [GUARD, ACTIVE_ROUTE], TUN, UPSTREAM, DIRECT))

    def test_audit_reports_what_could_take_traffic_away(self):
        for extra in (rule(50, '254'), rule(105, '254', '198.51.100.0/24'), rule(110, '2022'),
                      rule(200, '2022'), dict(rule(109, '254'), fwmark='0x1')):
            with self.subTest(rule=extra):
                self.assertTrue(policy.audit([*intact_rules(), extra], [GUARD, ACTIVE_ROUTE], TUN, UPSTREAM, DIRECT))
        for extra in (dict(ACTIVE_ROUTE, dev='eth0', metric=1), dict(ACTIVE_ROUTE, dst='1.0.0.0/8', dev='eth0'),
                      dict(GUARD, type='6'), dict(GUARD, metric=5)):
            with self.subTest(route=extra):
                self.assertTrue(policy.audit(intact_rules(), [GUARD, ACTIVE_ROUTE, extra], TUN, UPSTREAM, DIRECT))
        # Behind rule 110, and in other tables, nothing matters.
        self.assertEqual(policy.audit([*intact_rules(), rule(111, '254')],
                                      [GUARD, ACTIVE_ROUTE, {'dst': 'default', 'dev': 'eth0', 'table': '99'}],
                                      TUN, UPSTREAM, DIRECT), [])

    def test_attach_refuses_an_incomplete_policy(self):
        snapshot = {'rule': intact_rules(), 'route': [ACTIVE_ROUTE]}
        with mock.patch.object(policy, 'inspect_ip', lambda *args: snapshot[args[2]]), \
                mock.patch.object(policy.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'missing unreachable default'):
                policy.main(['attach', TUN, UPSTREAM, 'eth0'])
        run.assert_called_once()

    def test_wait_names_a_core_that_is_gone(self):
        with mock.patch.object(policy.os, 'kill', side_effect=ProcessLookupError):
            with self.assertRaisesRegex(ValueError, 'sing-box exited'):
                policy.main(['wait', TUN, ADDRESS, '1'])


class CommandTests(unittest.TestCase):
    """policy.py as the entrypoint runs it, on a made-up kernel."""

    def setUp(self):
        self.rules = [rule(0, '255'), rule(32766, '254'), rule(32767, '253')]
        self.routes = [{'dst': 'default', 'dev': 'eth0'}, {'dst': '172.17.0.0/16', 'dev': 'eth0'}]
        self.links = [{'ifname': 'eth0', 'addr_info': [{'family': 'inet', 'local': '172.17.0.5', 'prefixlen': 16}]}]
        self.device = 'eth0'
        self.writable = True

    def show(self, argv, text):
        self.assertEqual((argv[:2], text), (['/usr/sbin/ip', '-j'], True))
        what = argv[2:]
        if what == ['address', 'show']:
            return json.dumps(self.links)
        if what[:3] == ['-4', 'route', 'get']:
            if self.device is None:
                raise subprocess.CalledProcessError(2, argv)
            return json.dumps([{'dev': self.device}])
        if what == ['-N', '-4', 'rule', 'show']:
            return json.dumps(self.rules)
        self.assertEqual(what, ['-N', '-4', 'route', 'show', 'table', 'all'])
        return json.dumps(self.routes)

    def change(self, argv, check):
        self.assertEqual((argv[0], check), ('/usr/sbin/ip', True))
        if self.writable:
            self.rules, self.routes = apply([argv[1:]], self.rules, self.routes)

    def run_command(self, *args):
        """The exit status, or the message that stands for status 1, and what was printed."""
        status, text, errors = 0, io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'argv', ['policy.py', *args]), \
                mock.patch.object(subprocess, 'check_output', self.show), \
                mock.patch.object(subprocess, 'run', self.change), \
                contextlib.redirect_stdout(text), contextlib.redirect_stderr(errors):
            try:
                runpy.run_path(policy.__file__, run_name='__main__')
            except SystemExit as exit:
                status = exit.code
        return status, text.getvalue(), errors.getvalue()

    def assert_fail_closed(self, upstream):
        self.assertEqual(policy.audit(self.rules, self.routes, TUN, upstream, DIRECT, forwarding=False), [])

    def test_prepare(self):
        for upstream in (UPSTREAM, PUBLIC, OTHER, UPSTREAM):
            with self.subTest(upstream=upstream):
                self.assertEqual(self.run_command('prepare', TUN, ADDRESS, upstream), (0, 'eth0\n', ''))
                self.assert_fail_closed(upstream)

    def test_prepare_without_a_configuration(self):
        self.assertEqual(self.run_command('prepare', TUN, ADDRESS, PUBLIC)[0], 0)
        self.assertEqual(self.run_command('prepare'), (0, '', ''))
        self.assert_fail_closed(None)

    def test_unusable_configuration_still_gets_its_policy(self):
        docker0 = dict(tun_link(['UP'], '172.31.255.2/24'), ifname='docker0')
        taken = {'dst': '172.31.255.2/32', 'dev': 'other'}
        for name, change, upstream in (
                ('address of another interface', lambda: self.links.append(docker0), UPSTREAM),
                ('route', lambda: self.routes.append(taken), UPSTREAM),
                ('existing TUN', lambda: self.links.append(tun_link(['UP'], '10.9.9.9/30')), UPSTREAM),
                ('upstream in the TUN subnet', lambda: None, '172.31.255.2'),
                ('upstream without a route', lambda: setattr(self, 'device', None), UPSTREAM),
                ('upstream on loopback', lambda: setattr(self, 'device', 'lo'), UPSTREAM),
                ('upstream behind the TUN', lambda: setattr(self, 'device', TUN), PUBLIC)):
            with self.subTest(case=name):
                self.setUp()
                change()
                status, text, errors = self.run_command('prepare', TUN, ADDRESS, upstream)
                self.assertEqual((status, text), (3, ''))
                self.assertIn('docker-tun: ', errors)
                self.assert_fail_closed(upstream)

    def test_policy_that_cannot_be_ensured_is_another_status(self):
        def stay():
            self.writable = False
        for name, change in (('foreign rule', lambda: self.rules.append(rule(50, '254'))),
                             ('foreign route', lambda: self.routes.append(dict(ACTIVE_ROUTE, dev='other'))),
                             ('no effect', stay)):
            for args in (('prepare', TUN, ADDRESS, UPSTREAM), ('prepare',)):
                with self.subTest(case=name, args=args):
                    self.setUp()
                    change()
                    status, text, _ = self.run_command(*args)
                    self.assertIsInstance(status, str)      # sys.exit(text) is status 1
                    self.assertEqual(text, '')


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.settings = json.loads(Path(policy.__file__).with_name('sing-box.json').read_text())

    def test_template(self):
        self.assertEqual(config.runtime_settings(self.settings),
                         ('sing-tun0', '172.31.255.1/30', '192.168.5.34', 4066))

    def test_settings_the_deployment_cannot_work_without(self):
        tun, = self.settings['inbounds']
        server, = self.settings['dns']['servers']
        hijack = self.settings['route']['rules'][0]
        for target, key, value in ((tun, 'auto_route', True), (tun, 'dns_mode', 'hijack'),
                                   (tun, 'dns_mode', 'native'), (server, 'detour', None),
                                   (server, 'detour', 'direct'), (hijack, 'port', 5353),
                                   # Port 0 takes neither 53 nor anything else; no port at all takes every
                                   # port, ordinary traffic too (both measured with sing-box 1.14.4).
                                   (hijack, 'port', 0), (hijack, 'port', [0]),
                                   (hijack, 'port', []), (hijack, 'port', None),
                                   (hijack, 'action', 'route')):
            with self.subTest(key=key, value=value):
                kept = target.get(key)
                target[key] = value
                with self.assertRaises(ValueError):
                    config.runtime_settings(self.settings)
                target[key] = kept
        hijack['port'] = [53, 5353]
        tun['dns_mode'] = 'disabled'
        config.runtime_settings(self.settings)

    def test_icmp_check_holds_on_its_own(self):
        # runtime_settings refuses these hijacks earlier; the ICMP check must not rely on that order.
        reject = {'network': 'icmp', 'action': 'reject'}
        config.icmp_rejected_first([{'port': 53, 'action': 'hijack-dns'}, reject])
        for hijack in ({'action': 'hijack-dns'}, {'port': [], 'action': 'hijack-dns'},
                       {'port': 0, 'action': 'hijack-dns'}, {'port': 53, 'invert': True, 'action': 'hijack-dns'},
                       {'port': 53, 'port_range': ['1000:2000'], 'action': 'hijack-dns'},
                       {'port': 53, 'rule_set': ['wide'], 'action': 'hijack-dns'}):
            with self.subTest(hijack=hijack), self.assertRaisesRegex(ValueError, 'may take ICMP'):
                config.icmp_rejected_first([hijack, reject])

    def test_keys_are_read_as_the_core_reads_them(self):
        # The core takes an option in any letter case ("Port" is port; measured: "Server" changed the
        # upstream and "Action" turned a reject into hijack-dns) while Python sees another key.
        def trojan(key):
            return {'type': 'trojan', 'tag': 'trojan-in', 'fallback_for_alpn': {'http/1.1': {key: '127.0.0.1'}}}
        for name, change in (
                ('an action', lambda s: s['route']['rules'][-1].update(Action='hijack-dns')),
                ('a port', lambda s: s['route']['rules'][0].update(Port=8443)),
                ('a method', lambda s: s['route']['rules'][-1].update(Method='reply')),
                ('a port rewrite', lambda s: s['route']['rules'].insert(0, {
                    'network': 'udp', 'action': 'route-options', 'Override_Port': 5353})),
                ('the upstream', lambda s: s['outbounds'][0].update(Server='192.168.5.99')),
                ('auto_route', lambda s: s['inbounds'][0].update(Auto_Route=True)),
                # 1.14.4 folds ASCII only and refuses this key itself; refused here for any later core too.
                ('a key outside ASCII', lambda s: s['route']['rules'][0].update({'networK': 'tcp'})),
                ('an option inside a map', lambda s: s['inbounds'].append(trojan('Server')))):
            with self.subTest(case=name):
                settings = json.loads(json.dumps(self.settings))
                change(settings)
                with self.assertRaisesRegex(ValueError, 'is not lower-case'):
                    config.runtime_settings(settings)
        # A map's own keys are the user's, the options inside it are not; the schema's odd names stay allowed.
        settings = json.loads(json.dumps(self.settings))
        settings['dns']['servers'][0]['headers'] = {'Authorization': ['Bearer x'], 'X-Client': 'docker-tun'}
        settings['inbounds'].append(trojan('server'))
        settings['$schema'] = 'https://sing-box.sagernet.org/schema.json'
        config.runtime_settings(settings)

    def test_the_core_sends_only_to_the_upstream(self):
        # What sing-box check accepts and the examples of sing-box are full of.
        direct = {'type': 'direct', 'tag': 'direct'}
        for name, change in (
                ('another outbound', lambda s: s['outbounds'].append(direct)),
                ('an endpoint', lambda s: s.update(endpoints=[{'type': 'wireguard', 'tag': 'wg'}])),
                ('a rule to it', lambda s: s['route']['rules'].insert(0, {'ip_cidr': ['203.0.113.0/24'],
                                                                       'outbound': 'direct'})),
                ('bound outbound', lambda s: s['outbounds'][0].update(bind_interface='eth0')),
                ('bound DNS', lambda s: s['dns']['servers'][0].update(bind_interface='eth0')),
                ('default interface', lambda s: s['route'].update(default_interface='eth0')),
                ('detected interface', lambda s: s['route'].update(auto_detect_interface=True)),
                ('no DNS server', lambda s: s['dns'].update(servers=[])),
                ('ICMP not rejected', lambda s: s['route']['rules'].pop()),
                ('ICMP routed', lambda s: s['route']['rules'][-1].update(action='route')),
                # The core's own stack answers an echo that one of these lets past the ICMP reject.
                ('a rule to the proxy first', lambda s: s['route']['rules'].insert(1, {'ip_cidr': ['203.0.113.0/24'],
                                                                                    'outbound': 'proxy'})),
                ('ICMP to the proxy first', lambda s: s['route']['rules'].insert(1, {'network': ['icmp'],
                                                                                  'outbound': 'proxy'})),
                ('every network but TCP', lambda s: s['route']['rules'].insert(1, {'network': 'tcp', 'invert': True,
                                                                                'outbound': 'proxy'})),
                ('an empty network list', lambda s: s['route']['rules'].insert(1, {'network': [],
                                                                                'outbound': 'proxy'})),
                ('a logical rule', lambda s: s['route']['rules'].insert(1, {'type': 'logical', 'mode': 'or',
                                                                         'rules': [{'network': 'tcp'}],
                                                                         'outbound': 'proxy'})),
                ('DNS hijacked only for TCP', lambda s: s['route']['rules'][0].update(network='tcp')),
                ('DNS hijacked only for UDP', lambda s: s['route']['rules'][0].update(network=['udp'])),
                ('DNS hijacked for another inbound', lambda s: s['route']['rules'][0].update(inbound='other')),
                ('DNS hijacked on untagged TUN', lambda s: s['inbounds'][0].pop('tag')),
                ('DNS hijacked with IP condition', lambda s: s['route']['rules'][0].update(ip_cidr=['8.8.8.8/32'])),
                ('DNS hijacked inverted', lambda s: s['route']['rules'][0].update(invert=True)),
                ('UDP routed before DNS hijack', lambda s: s['route']['rules'].insert(0, {'network': 'udp',
                                                                                          'outbound': 'proxy'})),
                ('port 53 overridden away before hijack', lambda s: s['route']['rules'].insert(
                    0, {'network': 'udp', 'action': 'route-options', 'override_port': 5353})),
                ('DNS hijacked without a port', lambda s: s['route']['rules'].insert(1, {'action': 'hijack-dns'})),
                ('DNS hijacked with empty port list', lambda s: s['route']['rules'].insert(1, {'port': [],
                                                                                               'action': 'hijack-dns'})),
                ('DNS hijacked on port 0', lambda s: s['route']['rules'].insert(1, {'port': [53, 0],
                                                                                 'action': 'hijack-dns'})),
                ('DNS hijacked with port range', lambda s: s['route']['rules'].insert(1, {'port': 53,
                                                                                          'port_range': ['0:53'],
                                                                                          'action': 'hijack-dns'})),
                ('route-options overriding port', lambda s: s['route']['rules'].insert(1, {'action': 'route-options',
                                                                                           'override_port': 53})),
                # Ordinary traffic must not be hijacked, by a rule after the ICMP reject either.
                ('a hijack of every port', lambda s: s['route']['rules'].append({'action': 'hijack-dns'})),
                ('a hijack of every port, as []', lambda s: s['route']['rules'].append({'port': [],
                                                                                        'action': 'hijack-dns'})),
                ('a hijack of every port but 53', lambda s: s['route']['rules'].append({'port': 53, 'invert': True,
                                                                                        'action': 'hijack-dns'})),
                # The core joins port_range and the ports of a rule set to "port" (measured with 1.14.4).
                # Later rules match the rewritten port (measured: UDP 8443 rewritten to 53 was hijacked).
                ('UDP port rewritten to 53 first', lambda s: s['route']['rules'].insert(0, {
                    'network': 'udp', 'action': 'route-options', 'override_port': 53})),
                ('a port rewrite ahead of a later hijack', lambda s: s['route']['rules'].extend([
                    {'action': 'route-options', 'override_port': 5353}, {'port': 5353, 'action': 'hijack-dns'}])),
                # The core reads null in a port list as 0, the port of ICMP.
                ('a null port', lambda s: s['route']['rules'][0].update(port=[53, None])),
                ('a port that is a boolean', lambda s: s['route']['rules'][0].update(port=[53, True])),
                ('a hijack widened by port_range', lambda s: s['route']['rules'].append({
                    'port': 5353, 'port_range': ['1:65535'], 'action': 'hijack-dns'})),
                ('a hijack widened by a rule set', lambda s: s['route']['rules'].append({
                    'port': 5353, 'rule_set': ['wide'], 'action': 'hijack-dns'})),
                ('port 53 joined by port_range before hijack', lambda s: s['route']['rules'].insert(0, {
                    'network': ['tcp', 'udp'], 'port': 443, 'port_range': ['50:60'], 'outbound': 'proxy'})),
                ('port 53 joined by a rule set before hijack', lambda s: s['route']['rules'].insert(0, {
                    'network': ['tcp', 'udp'], 'port': 443, 'rule_set': ['dns-ports'], 'outbound': 'proxy'})),
                ('a logical hijack', lambda s: s['route']['rules'].append({'type': 'logical', 'mode': 'and',
                                                                           'rules': [{'port': 53}],
                                                                           'action': 'hijack-dns'})),
                # Only a port list shows what a hijack takes.
                ('a hijack by sniffed protocol', lambda s: s['route']['rules'].extend([
                    {'action': 'sniff'}, {'protocol': 'dns', 'action': 'hijack-dns'}])),
                ('a hijack by port range', lambda s: s['route']['rules'].append({'port_range': ['5300:5400'],
                                                                                 'action': 'hijack-dns'})),
                ('drop combined with no_drop', lambda s: s['route']['rules'][-1].update(method='drop', no_drop=True)),
                ('a reject that replies', lambda s: s['route']['rules'][-1].update(method='reply')),
                ('a reject that replies first', lambda s: s['route']['rules'].insert(1, {'action': 'reject',
                                                                                      'method': 'reply'})),
                ('the reject narrowed', lambda s: s['route']['rules'][-1].update(ip_cidr=['198.51.100.0/24'])),
                ('the reject inverted', lambda s: s['route']['rules'][-1].update(invert=True))):
            with self.subTest(case=name):
                settings = json.loads(json.dumps(self.settings))
                change(settings)
                with self.assertRaises(ValueError):
                    config.runtime_settings(settings)
        for name, change in (
                ('rule to the proxy', lambda s: s['route']['rules'].append({'ip_cidr': ['203.0.113.0/24'],
                                                                          'outbound': 'proxy'})),
                ('TCP and UDP before ICMP', lambda s: s['route']['rules'].insert(1, {'network': ['tcp', 'udp'],
                                                                                     'ip_cidr': ['203.0.113.0/24'],
                                                                                     'outbound': 'proxy'})),
                ('non-DNS port before hijack', lambda s: s['route']['rules'].insert(0, {'network': ['tcp', 'udp'],
                                                                                        'port': 443,
                                                                                        'outbound': 'proxy'})),
                ('split TCP and UDP DNS hijack', lambda s: s['route']['rules'].__setitem__(
                    slice(0, 1), [{'inbound': 'tun-in', 'network': 'tcp', 'port': 53, 'action': 'hijack-dns'},
                                  {'inbound': 'tun-in', 'network': 'udp', 'port': 53, 'action': 'hijack-dns'}])),
                ('DNS hijack for all inbounds', lambda s: s['route']['rules'][0].pop('inbound')),
                ('DNS hijacked on a port list', lambda s: s['route']['rules'][0].update(port=[53])),
                # Port 0, alone or listed, is not every port: such a rule cannot take port 53.
                ('port 0 before hijack', lambda s: s['route']['rules'].insert(0, {'network': ['tcp', 'udp'],
                                                                                  'port': 0, 'outbound': 'proxy'})),
                ('port [0] before hijack', lambda s: s['route']['rules'].insert(0, {'network': ['tcp', 'udp'],
                                                                                    'port': [0], 'outbound': 'proxy'})),
                ('another DNS port hijacked after the reject', lambda s: s['route']['rules'].append(
                    {'port': 5353, 'action': 'hijack-dns'})),
                ('a sniff first', lambda s: s['route']['rules'].insert(0, {'action': 'sniff'})),
                ('a reject before ICMP', lambda s: s['route']['rules'].insert(1, {'ip_cidr': ['198.51.100.0/24'],
                                                                                  'action': 'reject'})),
                ('a narrowed ICMP reject first', lambda s: s['route']['rules'].insert(0, {
                    'network': 'icmp', 'ip_cidr': ['198.51.100.0/24'], 'action': 'reject'})),
                ('a dropping reject', lambda s: s['route']['rules'][-1].update(method='drop')),
                ('a reject without drop', lambda s: s['route']['rules'][-1].update(no_drop=True)),
                ('a port rewrite after every hijack', lambda s: s['route']['rules'].insert(1, {
                    'network': ['tcp', 'udp'], 'port': 8080, 'action': 'route-options', 'override_port': 80})),
                ('a plain rule type', lambda s: s['route']['rules'][-1].update(type='default')),
                ('no detection', lambda s: s['route'].update(auto_detect_interface=False)),
                ('no endpoints', lambda s: s.update(endpoints=[])),
                ('ICMP as a word', lambda s: s['route']['rules'][-1].update(network='icmp'))):
            with self.subTest(case=name):
                settings = json.loads(json.dumps(self.settings))
                change(settings)
                config.runtime_settings(settings)


class ConfigCommandTests(unittest.TestCase):
    """config.py as the entrypoint and the host run it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / 'docker-tun.json'
        self.config.write_bytes(Path(config.__file__).with_name('sing-box.json').read_bytes())
        self.copy = self.root / 'run' / 'docker-tun.json'
        self.copy.parent.mkdir()

    def run_config(self, *args):
        return subprocess.run([sys.executable, '-I', '-B', config.__file__, str(self.config), *map(str, args)],
                              capture_output=True, text=True)

    def test_copy_holds_the_bytes_that_were_validated(self):
        self.copy.write_text('from before\n')
        self.copy.chmod(0o644)
        result = self.run_config('--copy-to', self.copy)
        self.assertEqual((result.returncode, result.stdout), (0, 'sing-tun0 172.31.255.1/30 192.168.5.34 4066\n'))
        self.assertEqual(self.copy.read_bytes(), self.config.read_bytes())
        self.assertEqual(self.copy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(path.name for path in self.copy.parent.iterdir()), ['docker-tun.json'])

    def test_private_configuration_stays_private_in_the_copy(self):
        self.config.chmod(0o600)
        self.copy.write_text('public before\n')
        self.copy.chmod(0o644)
        result = self.run_config('--copy-to', self.copy)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.copy.stat().st_mode & 0o777, 0o600)

    def test_source_named_dot_new_beside_the_target_is_preserved(self):
        source = self.copy.with_name(self.copy.name + '.new')
        original = self.config.read_bytes()
        source.write_bytes(original)
        result = subprocess.run([sys.executable, '-I', '-B', config.__file__, str(source), '--copy-to', str(self.copy)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(source.is_file(), 'source .new file was moved away')
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(self.copy.read_bytes(), original)
        self.assertEqual(self.copy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(path.name for path in self.copy.parent.iterdir()),
                         ['docker-tun.json', 'docker-tun.json.new'])

    def test_configuration_that_fails_leaves_no_copy(self):
        for text in ('{', json.dumps({'inbounds': []})):
            with self.subTest(text=text):
                self.copy.write_text('from before\n')
                self.config.write_text(text)
                result = self.run_config('--copy-to', self.copy)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f'docker-tun: invalid {self.config}', result.stderr)
                self.assertFalse(self.copy.exists())

    def test_copy_that_cannot_be_written_is_said_so(self):
        result = self.run_config('--copy-to', self.root / 'missing' / 'docker-tun.json')
        self.assertEqual(result.returncode, 1)
        self.assertIn('docker-tun: cannot write', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_copy_must_not_be_the_configuration_itself(self):
        original = self.config.read_bytes()
        link = self.root / 'same.json'
        link.symlink_to(self.config)
        for target in (self.config, link):
            with self.subTest(target=target.name):
                result = self.run_config('--copy-to', target)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.config.read_bytes(), original)

    def test_keys_given_twice_are_refused(self):
        # A second object for the same key keeps the first one's options in the core (measured: "route").
        text = self.config.read_text()
        twice = text.replace('"route": {', '"route": {"auto_detect_interface": true, "rules": []}, "route": {', 1)
        self.config.write_text(twice)
        result = self.run_config('--copy-to', self.copy)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("key 'route' appears twice in one object", result.stderr)
        self.assertFalse(self.copy.exists())

    def test_host_uses_are_unchanged(self):
        result = self.run_config('--set-proxy', '192.168.5.35', '4067')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.runtime_settings(json.loads(result.stdout))[2:], ('192.168.5.35', 4067))
        self.assertEqual(self.run_config('--set-proxy', '1.2.3.4', '5', '--copy-to', self.copy).returncode, 2)


if __name__ == '__main__':
    unittest.main()
