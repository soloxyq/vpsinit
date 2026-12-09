#!/usr/bin/env python3
"""IPv4 policy for the Docker TUN entrypoint. Only prepare and attach write routes; audit reads.

prepare exits with UNUSABLE when the policy is in force but the configuration cannot be used with it. It also puts
in the egress filter, a second layer under the routes; one that cannot be put in is only reported (on stderr, and
by "egress", which docker-tun-status runs), never a reason to keep the core down.
"""

import ipaddress
import json
import os
import re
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
# The egress filter, in the filter table of iptables-legacy. The host's kernel must have ip_tables loaded (Docker
# that uses iptables-legacy loads it; install.sh checks), and iptable_filter then loads on demand. Only what those
# two hold is used (addresses, interfaces, RETURN, DROP): any other match or target would have the host's kernel
# load a module of its own at the container's request.
SAVE = "/usr/sbin/iptables-legacy-save"
RESTORE = "/usr/sbin/iptables-legacy-restore"
EGRESS = "docker-tun-egress"        # jumped to first from OUTPUT: what may leave other than through the TUN
NO_FORWARD = "docker-tun-forward"   # jumped to first from FORWARD: nothing is forwarded (ip_forward is 1 here)
IPTABLES_TIMEOUT = 20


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


def egress_rules(tun, upstream, direct_cidrs):
    """The egress chain, in order, as (destination, out-interface, target).

    A socket bound to an interface skips the TUN route that does not lead out of it, meets the unreachable
    default, and the kernel then takes the destination to be on that link: it asks for it by ARP, and sends there
    whoever answers. The chain lets out what the routes let out directly (loopback, the TUN, the destinations that
    keep the main table: the same exceptions as the rules) and drops the rest. DROP and not REJECT, which would
    need a module of its own: a TCP connection that is bound past the TUN waits until it times out.
    """
    exceptions = sorted(desired_rules(upstream, direct_cidrs).items())
    return [(None, "lo", "RETURN"), *([(None, tun, "RETURN")] if tun else []),
            *((ipaddress.IPv4Network(dest), None, "RETURN") for priority, (dest, _) in exceptions if priority != 110),
            (None, None, "DROP")]


def let_out(tun, *, preparing=False):
    """Reserve a free name before starting the core. When auditing a running core, also accept its routed TUN."""
    if tun is None:
        return None
    for link in inspect_ip("-d", "link", "show"):
        if link["ifname"] != tun:
            continue
        # check_tun refuses *every* existing interface during prepare, including a persistent TUN or TAP.
        if preparing or link.get("linkinfo", {}).get("info_kind") != "tun" or link.get("link_type") != "none":
            return None
        routes = inspect_ip("-N", "-4", "route", "show", "table", "all")
        return tun if any(str(r.get("table")) == TABLE and is_tun_route(r, tun) for r in routes) else None
    return tun


def rule_text(rule):
    dest, interface, target = rule
    return " ".join([*(["-d", str(dest)] if dest else []), *(["-o", interface] if interface else []), "-j", target])


def plain_entry(words):
    """(destination, out-interface, target) of a rule of iptables-save that names nothing else; None otherwise."""
    options = dict(zip(words[::2], words[1::2]))
    if len(options) * 2 != len(words) or set(options) - {"-d", "-o", "-j"} or "-j" not in options:
        return None
    try:     # iptables keeps an address with its mask applied: one with host bits is no rule of this filter
        dest = ipaddress.IPv4Network(options["-d"]) if "-d" in options else None
    except ValueError:
        return None
    return dest, options.get("-o"), options["-j"]


# In save output chain/interface names are bare. Only the options printed using xtables_save_string()
# may consume quoted text across an LF. For other extensions an ambiguous quote ends the audit.
SAVE_WORD = re.compile(
    r'-(?:A|i|o|j|g|m) [^ \n]+'
    r'|--(?:comment|helper|log-prefix|ulog-prefix|nflog-prefix|nfacct-name|path) +"(?:[^"\\]|\\.)*"(?= |\n|\Z)'
    r'|"(?:[^"\\\n]|\\[^\n])*"(?= |\n|\Z)|[^ "\n][^ \n]*', re.S)


def save_records(text):
    """Yield complete records. A quoted extension string can contain literal LF, even before a colon or '*filter'."""
    pos = 0
    while pos < len(text):
        start = pos
        if text.startswith("-A ", pos):
            while pos < len(text) and text[pos] != "\n":
                if text[pos] == " ":
                    pos += 1
                    continue
                word = SAVE_WORD.match(text, pos)
                if word is None:
                    raise ValueError("cannot read quoted argument in iptables-legacy-save rule")
                pos = word.end()
        else:
            end = text.find("\n", pos)
            pos = len(text) if end < 0 else end
        yield text[start:pos]
        pos += 1


def filter_chains(text):
    """The rules of every chain of the filter table in iptables-save's output, in order: {chain: [words]}.

    Split as save writes it, at newlines and single blanks. It prints chain and interface names bare, whatever they
    hold: any other way of splitting takes a quote, a \\x1f or a no-break space in one for a separator, and reads a
    chain named like one of this filter's as that chain. Only the strings of extensions are quoted, and a rule with
    one is no rule of this filter however it is split.
    """
    chains, table, seen = {}, None, False
    for line in save_records(text):
        if line.startswith("*"):
            table = line[1:]
            seen = seen or table == "filter"
        elif table != "filter":
            continue
        elif line.startswith(":"):
            fields = line[1:].split(" ")
            if len(fields) != 3 or fields[0] in chains:
                raise ValueError(f"iptables-legacy-save printed a chain that cannot be read: {line!r}")
            chains[fields[0]] = []
        elif line.startswith("-A "):
            words = line.split(" ")
            if words[1] not in chains:
                raise ValueError(f"iptables-legacy-save printed a rule of a chain it did not name: {line!r}")
            chains[words[1]].append(words[2:])
    if not seen:
        raise ValueError("iptables-legacy-save printed no filter table")
    return chains


def egress_audit(chains, tun, upstream, direct_cidrs):
    """Why a socket bound to an interface could send public IPv4 past the TUN, or this namespace forward; empty
    while the filter is intact. Each chain must hold exactly its rules and be the first thing its hook does."""
    problems = []
    for hook, chain, wanted in (("OUTPUT", EGRESS, egress_rules(tun, upstream, direct_cidrs)),
                                ("FORWARD", NO_FORWARD, [(None, None, "DROP")])):
        first = chains.get(hook, [])[:1]
        if [plain_entry(words) for words in first] != [(None, None, chain)]:
            problems.append(f"{hook} does not jump to {chain} first" + (f" but to -A {hook} {' '.join(first[0])}"
                                                                        if first else ""))
        if chain not in chains:
            problems.append(f"missing chain {chain}")
            continue
        present = [plain_entry(words) for words in chains[chain]]
        if present != wanted:
            texts = [rule_text(rule) if rule else " ".join(words) for rule, words in zip(present, chains[chain])]
            problems.append(f"chain {chain} holds [{'; '.join(texts)}], expected [{'; '.join(map(rule_text, wanted))}]")
    return problems


def iptables(argv, data=None):
    """Run iptables-legacy-save or -restore; what it said when it failed, with the line of the input it names."""
    name = os.path.basename(argv[0])
    try:
        result = subprocess.run(argv, input=data, capture_output=True, text=True, timeout=IPTABLES_TIMEOUT)
    except FileNotFoundError:
        raise RuntimeError(f"there is no {argv[0]}: the image lacks the package iptables") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{name} took more than {IPTABLES_TIMEOUT}s") from None
    if result.returncode:
        said = " ".join((result.stderr or result.stdout).split())
        if "do you need to insmod?" in said:    # libiptc's words for a kernel without ip_tables
            said += ("; the host's kernel has no ip_tables loaded, and a container cannot load it: on the host, "
                     "modprobe ip_tables and list it in /etc/modules-load.d/, then restart the container")
        # restore names only the number: "line 5 failed", or "Error occurred at line: 5" for a bad argument.
        number = re.search(r"\bline:? ([0-9]+)", said)
        lines = (data or "").splitlines()
        if number and 0 < int(number[1]) <= len(lines):
            said += f" ({lines[int(number[1]) - 1]})"
        raise RuntimeError(f"{name} failed with status {result.returncode}: {said or 'no message'}")
    return result.stdout


def egress_script(chains, tun, upstream, direct_cidrs):
    """iptables-legacy-restore --noflush input that makes the filter whole in one commit, whatever it holds now.

    Naming a chain that exists empties it, and one that does not creates it; the jumps that are there go, and
    one goes in first. Rules of others are left as they are: after the jump they can drop more, never let more out.
    """
    lines = ["*filter", f":{EGRESS} - [0:0]", f":{NO_FORWARD} - [0:0]"]
    for hook, chain in (("OUTPUT", EGRESS), ("FORWARD", NO_FORWARD)):
        jumps = sum(plain_entry(words) == (None, None, chain) for words in chains.get(hook, []))
        lines += [f"-D {hook} -j {chain}"] * jumps + [f"-I {hook} 1 -j {chain}"]
    lines += [f"-A {EGRESS} {rule_text(rule)}" for rule in egress_rules(tun, upstream, direct_cidrs)]
    lines += [f"-A {NO_FORWARD} -j DROP", "COMMIT", ""]
    return "\n".join(lines)


def guard_egress(tun, upstream):
    """Put the egress filter in, or say why it is not; never raises. The routes stand alone without it: a core
    kept down would not close what it closes, and the repair (installing iptables) goes through the core."""
    try:
        tun = let_out(tun, preparing=True)
        chains = filter_chains(iptables([SAVE, "-t", "filter"]))
        if not egress_audit(chains, tun, upstream, DIRECT_CIDRS):
            return
        try:
            iptables([RESTORE, "--noflush", "-w", "5"], egress_script(chains, tun, upstream, DIRECT_CIDRS))
            failed = None
        except RuntimeError as exc:
            failed = exc    # it may have committed all the same (killed late, or the counters refused): look
        problems = egress_audit(filter_chains(iptables([SAVE, "-t", "filter"])), tun, upstream, DIRECT_CIDRS)
        if problems:
            raise ValueError(f"{failed}; " * bool(failed) + "not intact after it was put in: " + "; ".join(problems))
        if failed:
            print(f"docker-tun: {failed}; the egress filter is in place all the same", file=sys.stderr)
    except Exception as exc:    # whatever it is: TypeError as much as OSError
        print(f"docker-tun: the egress filter is not in place ({exc}); the core starts all the same, and "
              "docker-tun-status reports it", file=sys.stderr)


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
    guard_egress(tun, upstream)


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
    elif action == "egress":
        upstream, = params
        allowed = let_out(tun)
        problems = egress_audit(filter_chains(iptables([SAVE, "-t", "filter"])), allowed, upstream, DIRECT_CIDRS)
        if problems:
            raise ValueError("; ".join(problems))
        rules = egress_rules(allowed, upstream, DIRECT_CIDRS)[:-1]
        print(f"OUTPUT first to {EGRESS}: {', '.join(interface or str(dest) for dest, interface, _ in rules)} "
              f"return, the rest drops; FORWARD first to {NO_FORWARD}: everything drops"
              + ("" if allowed else f" ({tun} is not the routed TUN, not let out)"))
    else:
        raise ValueError(f"Unknown operation {action}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Unusable as exc:
        print(f"docker-tun: {exc}", file=sys.stderr)
        sys.exit(UNUSABLE)
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"docker-tun: {exc}")
