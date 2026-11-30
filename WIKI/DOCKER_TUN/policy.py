#!/usr/bin/env python3
"""IPv4 policy for the Docker TUN entrypoint. Only prepare and attach write routes; audit reads.

prepare exits with UNUSABLE when the policy is in force but the configuration cannot be used with it.
"""

import ipaddress
import json
import os
import subprocess
import sys
import time


# Destinations that keep the container's own routes. The only copy: startup and diagnostics read it.
DIRECT_CIDRS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "224.0.0.0/24")
TABLE = "2022"
GUARD_METRIC = 32767
TUN_METRIC = 10
IP = "/usr/sbin/ip"
LEGACY = {(100, "192.168.5.0/24"), (101, "172.17.0.0/16"), (104, "224.0.0.0/4")}
UNUSABLE = 3


class Unusable(ValueError):
    """The policy is in force, but the core cannot be started with this configuration."""


def inspect_ip(*args):
    return json.loads(subprocess.check_output([IP, "-j", *args], text=True))


def plain_rule(rule):
    """Return the destination and table of a plain lookup; reject extra selectors."""
    allowed = {"priority", "src", "dst", "dstlen", "table", "protocol"}
    if set(rule) - allowed or rule.get("src", "all") != "all":
        return None
    table = str(rule.get("table", ""))
    table = {"local": "255", "main": "254"}.get(table, table)
    dest = rule.get("dst", "all")
    if dest != "all":
        if "/" not in dest and "dstlen" in rule:
            dest += "/" + str(rule["dstlen"])
        dest = str(ipaddress.IPv4Network(dest))
    return dest, table


def is_guard(route):
    allowed = {"table", "dst", "type", "metric", "protocol", "flags"}
    return (not (set(route) - allowed) and not route.get("flags")
            and str(route.get("protocol", "boot")) in {"3", "boot"}
            and route.get("dst") == "default" and str(route.get("type")) in {"7", "unreachable"}
            and route.get("metric") == GUARD_METRIC)


def is_tun_route(route, tun):
    allowed = {"table", "dst", "type", "dev", "scope", "metric", "protocol", "flags"}
    return (not (set(route) - allowed) and set(route.get("flags", [])) <= {"linkdown"}
            and str(route.get("protocol", "boot")) in {"3", "boot"}
            and str(route.get("type", "unicast")) in {"1", "unicast"}
            and str(route.get("scope")) in {"253", "link"} and tun and route.get("dev") == tun
            and route.get("dst") == "default" and route.get("metric") == TUN_METRIC)


def desired_rules(upstream, direct_cidrs):
    """Every policy rule of this deployment by priority, as plain_rule() describes it.

    Without an upstream (no readable configuration) there is nothing to except but the direct ranges.
    """
    networks = [ipaddress.IPv4Network(cidr) for cidr in direct_cidrs]
    if len(networks) > 10:
        raise ValueError("At most 10 direct CIDRs fit in rule slots 100 through 109")
    desired = {100 + index: (str(net), "254") for index, net in enumerate(networks)}
    if upstream is not None:
        proxy = ipaddress.IPv4Address(upstream)
        if not any(proxy in net for net in networks):
            desired[99] = (f"{proxy}/32", "254")
    desired[110] = ("all", TABLE)
    return desired


def own_exception(priority, match):
    """A rule for an upstream that this deployment may have written: its own slot, one host, main."""
    return priority == 99 and match[1] == "254" and match[0].endswith("/32")


def foreign_rule(priority, rule):
    """True for a rule that could take traffic ahead of, or into, this deployment's table."""
    return priority <= 110 or str(rule.get("table")) == TABLE


def rule_command(action, priority, dest, table):
    args = ["-4", "rule", action, "priority", str(priority)]
    if dest != "all":
        args.extend(["to", dest])
    return [*args, "lookup", "main" if table == "254" else table]


def plan(rules, routes, tun, upstream, direct_cidrs):
    """The ip commands that complete the policy, after every rule and route of it has been looked at."""
    guard = False
    for route in routes:
        if str(route.get("table", "254")) == TABLE:
            if is_guard(route):
                guard = True
            elif not is_tun_route(route, tun):
                raise ValueError(f"Unmanaged route in table {TABLE}: {route}")

    desired = desired_rules(upstream, direct_cidrs)
    present = set()
    obsolete = []
    for rule in rules:
        priority = int(rule["priority"])
        match = plain_rule(rule)
        if priority == 0 and match == ("all", "255"):
            continue
        if priority in desired and match == desired[priority] and priority not in present:
            present.add(priority)
        elif match and (match[1] == "254" and (priority, match[0]) in LEGACY or own_exception(priority, match)):
            obsolete.append(rule_command("del", priority, *match))
        elif foreign_rule(priority, rule):
            raise ValueError(f"Conflicting IPv4 policy rule: {rule}")

    commands = []
    if not guard:
        commands.append(["-4", "route", "add", "unreachable", "default", "table", TABLE,
                         "metric", str(GUARD_METRIC)])
    # Install the fallback before exceptions. Existing terminal rules stay in place.
    if 110 not in present:
        commands.append(rule_command("add", 110, *desired[110]))
    commands.extend(obsolete)
    for priority in sorted(desired.keys() - {110}):
        if priority not in present:
            commands.append(rule_command("add", priority, *desired[priority]))
    return commands


def check_tun(links, routes, tun, address, upstream):
    """Refuse a TUN that the core could not create, or whose subnet is in use elsewhere."""
    network = ipaddress.IPv4Interface(address).network
    proxy = ipaddress.IPv4Address(upstream)
    if proxy in network:
        raise Unusable(f"SOCKS5 address {proxy} overlaps TUN subnet {network}")
    for link in links:
        if link["ifname"] == tun:
            raise Unusable(f"Interface {tun} already exists")
        for addr in link.get("addr_info", []):
            if addr["family"] == "inet":
                other = ipaddress.IPv4Interface(f"{addr['local']}/{addr['prefixlen']}").network
                if other.overlaps(network):
                    raise Unusable(f"TUN subnet {network} overlaps {link['ifname']} address {other}")
    for route in routes:
        dest = route.get("dst", "default")
        if dest not in {"default", "0.0.0.0/0"} and ipaddress.IPv4Network(dest).overlaps(network):
            raise Unusable(f"TUN subnet {network} overlaps existing route {dest}")


def audit(rules, routes, tun, upstream, direct_cidrs, forwarding=True):
    """Why public IPv4 may miss the TUN or leave directly; empty while both layers are intact.

    The rules must send everything but the direct ranges to the table, and the table must
    hold the unreachable fallback and, with the core up, the TUN default, and nothing else
    that could match.
    """
    problems = []
    desired = desired_rules(upstream, direct_cidrs)
    missing = dict(desired)
    for rule in rules:
        priority = int(rule["priority"])
        match = plain_rule(rule)
        if priority == 0 and match == ("all", "255"):
            continue
        if priority in missing and match == missing[priority]:
            del missing[priority]
        elif foreign_rule(priority, rule):
            problems.append(f"unexpected rule {rule}")
    problems.extend(f"missing rule {priority} to {dest} lookup {table}"
                    for priority, (dest, table) in sorted(missing.items()))
    table = [route for route in routes if str(route.get("table", "254")) == TABLE]
    if not any(map(is_guard, table)):
        problems.append(f"missing unreachable default in table {TABLE}")
    if forwarding and not any(is_tun_route(route, tun) for route in table):
        problems.append(f"missing default dev {tun} in table {TABLE}")
    problems.extend(f"unexpected route {route}" for route in table
                    if not is_guard(route) and not is_tun_route(route, tun))
    return problems


def snapshot():
    return (inspect_ip("-N", "-4", "rule", "show"),
            inspect_ip("-N", "-4", "route", "show", "table", "all"))


def ready(links, tun, address):
    for link in links:
        if link["ifname"] == tun:
            addresses = [f"{a['local']}/{a['prefixlen']}" for a in link.get("addr_info", [])
                         if a["family"] == "inet"]
            return "UP" in link.get("flags", []) and addresses == [address]
    return False


def lookup_dev(address):
    route, = inspect_ip("-4", "route", "get", address)
    return route["dev"]


def ensure(tun, upstream):
    """Create or put back the guard and the rules, and make sure of them."""
    for command in plan(*snapshot(), tun, upstream, DIRECT_CIDRS):
        subprocess.run([IP, *command], check=True)
    problems = audit(*snapshot(), tun, upstream, DIRECT_CIDRS, forwarding=False)
    if problems:
        raise ValueError("Policy is not intact: " + "; ".join(problems))


def uplink(tun, address, upstream):
    """The device that leads to the upstream, once the configuration has been found usable."""
    check_tun(inspect_ip("address", "show"), snapshot()[1], tun, address, upstream)
    try:
        dev = lookup_dev(upstream)
    except subprocess.CalledProcessError:
        raise Unusable(f"SOCKS5 endpoint {upstream} has no route") from None
    if dev in {tun, "lo"}:
        raise Unusable(f"SOCKS5 endpoint {upstream} is not reachable on an uplink ({dev})")
    return dev


def main(args):
    if args == ["direct-cidrs"]:
        print(*DIRECT_CIDRS)
        return
    if args == ["prepare"]:         # no readable configuration: what holds without one
        ensure(None, None)
        return
    action, tun, *params = args
    if action == "prepare":
        address, upstream = params
        ensure(tun, upstream)
        print(uplink(tun, address, upstream))
    elif action == "wait":
        address, pid = params
        for _ in range(50):
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                raise ValueError("sing-box exited before its TUN was ready") from None
            if ready(inspect_ip("address", "show"), tun, address):
                return
            time.sleep(0.2)
        raise ValueError(f"Timed out waiting for interface {tun} to be UP with IPv4 {address}")
    elif action == "attach":
        upstream, dev = params
        subprocess.run([IP, "-4", "route", "replace", "default", "dev", tun, "table", TABLE,
                        "metric", str(TUN_METRIC)], check=True)
        problems = audit(*snapshot(), tun, upstream, DIRECT_CIDRS)
        if problems:
            raise ValueError("Policy is not intact after attaching TUN: " + "; ".join(problems))
        # Avoid testing the upstream's own direct exception as a public destination.
        probe = "1.1.1.1" if upstream == "8.8.8.8" else "8.8.8.8"
        if lookup_dev(probe) != tun or lookup_dev(upstream) != dev:
            raise ValueError("Unexpected public or SOCKS5 route after attaching TUN")
    elif action == "audit":
        upstream, = params
        problems = audit(*snapshot(), tun, upstream, DIRECT_CIDRS)
        if problems:
            raise ValueError("; ".join(problems))
        print(f"{len(desired_rules(upstream, DIRECT_CIDRS))} rules, table {TABLE} default dev {tun} over unreachable")
    else:
        raise ValueError(f"Unknown operation {action}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Unusable as exc:
        print(f"docker-tun: {exc}", file=sys.stderr)
        sys.exit(UNUSABLE)
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"docker-tun: {exc}")
