#!/usr/bin/env python3
"""IPv4 policy for the Docker TUN entrypoint. Only prepare and attach write routes."""

import ipaddress
import json
import os
import subprocess
import sys
import time


TABLE = "2022"
GUARD_METRIC = 32767
TUN_METRIC = 10
IP = "/usr/sbin/ip"
LEGACY = {(100, "192.168.5.0/24"), (101, "172.17.0.0/16"), (104, "224.0.0.0/4")}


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
            and str(route.get("scope")) in {"253", "link"} and route.get("dev") == tun
            and route.get("dst") == "default" and route.get("metric") == TUN_METRIC)


def rule_command(action, priority, dest, table):
    args = ["-4", "rule", action, "priority", str(priority)]
    if dest != "all":
        args.extend(["to", dest])
    return [*args, "lookup", "main" if table == "254" else table]


def plan(rules, routes, links, tun, address, upstream, direct_cidrs):
    """Preflight the complete snapshot before returning any ip command."""
    network = ipaddress.IPv4Interface(address).network
    proxy = ipaddress.IPv4Address(upstream)
    if proxy in network:
        raise ValueError(f"SOCKS5 address {proxy} overlaps TUN subnet {network}")
    for link in links:
        if link["ifname"] == tun:
            raise ValueError(f"Interface {tun} already exists")
        for addr in link.get("addr_info", []):
            if addr["family"] == "inet":
                other = ipaddress.IPv4Interface(f"{addr['local']}/{addr['prefixlen']}").network
                if other.overlaps(network):
                    raise ValueError(f"TUN subnet {network} overlaps {link['ifname']} address {other}")
    guard = False
    for route in routes:
        if str(route.get("table", "254")) == TABLE:
            if is_guard(route):
                guard = True
            elif not is_tun_route(route, tun):
                raise ValueError(f"Unmanaged route in table {TABLE}: {route}")
        dest = route.get("dst", "default")
        if dest not in {"default", "0.0.0.0/0"} and ipaddress.IPv4Network(dest).overlaps(network):
            raise ValueError(f"TUN subnet {network} overlaps existing route {dest}")

    networks = [ipaddress.IPv4Network(cidr) for cidr in direct_cidrs]
    if len(networks) > 10:
        raise ValueError("At most 10 direct CIDRs fit in rule slots 100 through 109")
    desired = {100 + index: (str(net), "254") for index, net in enumerate(networks)}
    if not any(proxy in net for net in networks):
        desired[99] = (f"{proxy}/32", "254")
    desired[110] = ("all", TABLE)
    present = set()
    obsolete = []
    for rule in rules:
        priority = int(rule["priority"])
        match = plain_rule(rule)
        if priority == 0 and match == ("all", "255"):
            continue
        if priority in desired and match == desired[priority] and priority not in present:
            present.add(priority)
        elif match and match[1] == "254" and (priority, match[0]) in LEGACY:
            obsolete.append(rule_command("del", priority, *match))
        elif priority <= 110 or str(rule.get("table")) == TABLE:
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


def main(args):
    action, tun, *params = args
    if action == "prepare":
        address, upstream, *direct = params
        rules = inspect_ip("-N", "-4", "rule", "show")
        routes = inspect_ip("-N", "-4", "route", "show", "table", "all")
        links = inspect_ip("address", "show")
        for command in plan(rules, routes, links, tun, address, upstream, direct):
            subprocess.run([IP, *command], check=True)
        dev = lookup_dev(upstream)
        if dev in {tun, "lo"}:
            raise ValueError(f"SOCKS5 endpoint {upstream} is not reachable on an uplink ({dev})")
        print(dev)
    elif action == "wait":
        address, pid = params
        for _ in range(50):
            os.kill(int(pid), 0)
            if ready(inspect_ip("address", "show"), tun, address):
                return
            time.sleep(0.2)
        raise ValueError(f"Timed out waiting for interface {tun} to be UP with IPv4 {address}")
    elif action == "attach":
        upstream, uplink = params
        subprocess.run([IP, "-4", "route", "replace", "default", "dev", tun, "table", TABLE,
                        "metric", str(TUN_METRIC)], check=True)
        # Avoid testing the upstream's own direct exception as a public destination.
        probe = "1.1.1.1" if upstream == "8.8.8.8" else "8.8.8.8"
        if lookup_dev(probe) != tun or lookup_dev(upstream) != uplink:
            raise ValueError("Unexpected public or SOCKS5 route after attaching TUN")
    else:
        raise ValueError(f"Unknown operation {action}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"docker-tun: {exc}")
