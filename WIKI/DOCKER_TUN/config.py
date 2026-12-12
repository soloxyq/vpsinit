"""Read the IPv4 TUN and SOCKS5 settings shared by startup and diagnostics."""

import argparse
import ipaddress
import json
import os
import re
import sys
import tempfile
from pathlib import Path

# Route rule actions that let the next rule decide.
NON_FINAL = ("sniff", "resolve", "route-options")
# The core (Go) also takes "Port" or "PORT" for the option port, where Python sees another key. Every option
# of sing-box 1.14.4 is lower-case snake_case but these two; the options in MAP_OPTIONS hold maps whose keys
# are the user's own (header, domain or interface names), not options.
ODD_KEYS = {"$schema", "alterId"}
MAP_OPTIONS = {"headers", "extra_headers", "predefined", "interface_address", "network_interface_address",
               "fallback_for_alpn", "handshake_for_server_name", "servers", "torrc"}
# Additional clients and services (NTP, HTTP clients, etc.) can open sockets of their own.
# Keep the existing empty endpoints list and disabled experimental cache compatible.
TOP_LEVEL_OPTIONS = {"$schema", "log", "dns", "certificate", "inbounds", "outbounds", "route",
                     "endpoints", "experimental"}


def unique_keys(pairs):
    """For json.loads: refuse a key given twice in one object, which the core may merge where Python keeps
    only the last (measured: a second "route" object leaves the first one's auto_detect_interface on)."""
    keys = [key for key, _ in pairs]
    for key in keys:
        if keys.count(key) > 1:
            raise ValueError("key {!r} appears twice in one object".format(key))
    return dict(pairs)


def check_options(value, data=False):
    """Check option names and TLS spoofing wherever they occur; data marks a map's own keys."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not data:
                if key not in ODD_KEYS and not re.fullmatch(r"[a-z0-9_]+", key):
                    raise ValueError("key {!r} is not lower-case: sing-box would read it as the option {!r}".format(
                        key, key.lower()))
                if key == "tls_spoof" and item:
                    raise ValueError("tls_spoof requires NET_RAW")
                if key == "tls" and isinstance(item, dict) and item.get("spoof"):
                    raise ValueError("tls.spoof requires NET_RAW")
            check_options(item, not data and key in MAP_OPTIONS and isinstance(item, dict))
    elif isinstance(value, list):
        for item in value:
            check_options(item)


def proxy_outbound(settings):
    tag = settings["route"]["final"]
    proxy, = (item for item in settings["outbounds"] if item.get("tag") == tag)
    return proxy


def items(value):
    """Every key and value at any depth of the JSON document."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key, item
            yield from items(item)
    elif isinstance(value, list):
        for item in value:
            yield from items(item)


def listed(value):
    return value if isinstance(value, list) else [value]


def ports_named(rule):
    """The only destination ports a rule can match, as the core reads it; None when "port" alone does not say.

    Measured with sing-box 1.14.4: a missing "port", null and [] leave the port unchecked, so the rule
    takes every port; a lone 0 is the list [0], which takes neither port 53 nor an ordinary one; and
    port_range, like the ports of any rule set the rule names, is joined to the list, not cut from it.
    """
    value = rule.get("port")
    if value is None or value == [] or rule.get("port_range") or rule.get("rule_set"):
        return None
    ports = listed(value)
    if not all(type(port) is int and 0 <= port <= 65535 for port in ports):     # the core reads null as 0
        raise ValueError("route rule {} names a port that is not a whole number from 0 to 65535".format(rule))
    return set(ports)


def dns_hijacked_first(rules, tun_tag):
    """Both TCP and UDP on port 53 of the TUN inbound must be hijacked, by a rule that names port 53, ahead
    of any rule that could take them; and no hijack may take ordinary traffic, as one naming no port does."""
    rewriting = None
    for rule in rules:      # a logical rule cannot name ports: sing-box check refuses "port" on it
        if rule.get("action") == "hijack-dns":
            if ports_named(rule) is None or rule.get("invert"):
                raise ValueError("route rule {} would hijack ordinary traffic as DNS: hijack-dns must name its "
                                 "ports in \"port\" alone, without port_range or rule_set, and not be "
                                 "inverted".format(rule))
            if rewriting:   # later rules match the new port (measured: 8443 rewritten to 53 was hijacked)
                raise ValueError("route rule {} changes the destination port ahead of hijack-dns rule {}, which "
                                 "may then take ordinary traffic as DNS or miss DNS".format(rewriting, rule))
        elif rule.get("action") in NON_FINAL and rule.get("override_port"):
            rewriting = rewriting or rule
    needed = {"tcp", "udp"}
    for rule in rules:
        action = rule.get("action", "route")
        networks = set(listed(rule.get("network") or []))
        inbounds = set(listed(rule.get("inbound") or []))
        ports = ports_named(rule)
        plain = rule.get("type", "default") == "default" and not rule.get("invert")
        if plain and inbounds and (not tun_tag or tun_tag not in inbounds):
            continue
        if plain and ports is not None and 53 not in ports:
            continue
        touched = needed if not (plain and networks) else (needed & networks)
        if not touched:
            continue
        if action == "hijack-dns":          # names its ports: the loop above made sure
            if (plain and 53 in ports
                    and not set(rule) - {"type", "inbound", "network", "port", "action"}):
                needed -= touched
                if not needed:
                    return
        elif action not in NON_FINAL:       # none rewrites the port: the loop above made sure
            raise ValueError("route rule {} comes before DNS hijack on port 53 and may take DNS".format(rule))
    raise ValueError("no route rule hijacks all {} DNS on port 53 for the TUN inbound".format(
        " and ".join(sorted(needed))))


def icmp_rejected_first(rules):
    """A rule must reject all ICMP, ahead of every rule that could take some of it.

    SOCKS5 cannot carry ICMP: an echo that reaches the SOCKS5 outbound, or a reject with the method
    "reply", is answered by the core's own stack, so a ping of any public address succeeds even while
    the upstream is down (measured on WSL with the same core). A rule ahead of that reject may take
    ICMP unless it only annotates, only rejects, is limited to TCP and UDP, or hijacks DNS by port.
    """
    for rule in rules:
        action = rule.get("action", "route")
        networks = set(listed(rule.get("network") or []))   # none at all matches every network
        inverted = bool(rule.get("invert"))
        takes_icmp = inverted or not networks or "icmp" in networks
        if action == "reject":
            if rule.get("method") == "drop" and rule.get("no_drop"):
                raise ValueError("route rule {} combines method drop with no_drop".format(rule))
            if rule.get("method", "default") not in ("default", "drop"):
                if takes_icmp:
                    raise ValueError("route rule {} answers ICMP echo requests itself".format(rule))
            elif (networks == {"icmp"} and rule.get("type", "default") == "default"
                  and not set(rule) - {"type", "network", "action", "method", "no_drop"}):
                return
        elif takes_icmp and not (action in NON_FINAL and not rule.get("override_port")) and not (
                action == "hijack-dns" and not inverted     # ICMP has no port: the core matches it as 0
                and 0 not in (ports_named(rule) or {0})):
            raise ValueError("route rule {} comes before the ICMP reject and may take ICMP".format(rule))
    raise ValueError("no route rule rejects all ICMP without other conditions, which SOCKS5 cannot carry")


def write_copy(path, data):
    """Replace path with data at once, through a private file beside it."""
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.chmod(temporary, 0o600)
        os.replace(temporary, str(path))
    finally:
        if os.path.lexists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                pass


def runtime_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError("configuration must be a JSON object")
    check_options(settings)
    extra = sorted(set(settings) - TOP_LEVEL_OPTIONS)
    if extra:
        raise ValueError("top-level option(s) not allowed in this deployment: " + ", ".join(map(repr, extra)))
    tun, = (item for item in settings["inbounds"] if item.get("type") == "tun")
    proxy = proxy_outbound(settings)
    rules = settings["route"]["rules"]
    # What sing-box check accepts but this deployment cannot work without.
    if tun.get("auto_route"):
        raise ValueError("auto_route must stay off: policy.py owns the rules and table 2022")
    if "iproute2_table_index" in tun:
        raise ValueError("omit iproute2_table_index: policy.py owns table 2022")
    # Any other mode takes UDP to the TUN's next address as DNS on every port, ahead of the route rules
    # (protocol/tun/inbound.go JudgeFlow), and on Linux sets DNS in systemd-resolved, which is not here.
    if tun.get("dns_mode") not in (None, "", "disabled"):
        raise ValueError("dns_mode must stay disabled: only the route rules may hijack DNS")
    # The core sends nothing itself but to the upstream: any other outbound would be a way out of
    # the policy's sight, and one bound to an interface takes the kernel's on-link path past table 2022.
    if settings["outbounds"] != [proxy]:
        raise ValueError("the SOCKS5 outbound must be the only outbound")
    if settings.get("endpoints") not in (None, []):
        raise ValueError("endpoints are not part of this deployment")
    # The core runs as UID 990 (docker-tun-core): a file that it would make where only root may write stops it at
    # start, which sing-box check cannot see, as it starts nothing. It logs to stderr, which docker logs reads:
    # sing-box takes "stderr" and "stdout" for the console, any other output for a file ("/dev/stderr" too).
    if (settings.get("log") or {}).get("output") not in (None, "", "stderr", "stdout"):
        raise ValueError("log.output: the core runs as UID 990 and cannot make a log file; log to stderr, "
                         "which docker logs keeps")
    experimental = settings.get("experimental") or {}
    if not isinstance(experimental, dict) or set(experimental) - {"cache_file"}:
        raise ValueError("experimental only supports a disabled cache_file in this deployment")
    if (experimental.get("cache_file") or {}).get("enabled"):
        raise ValueError("experimental.cache_file: the core runs as UID 990, which cannot write it where root may")
    for rule in rules:
        if rule.get("outbound", proxy["tag"]) != proxy["tag"]:
            raise ValueError(f"route rule {rule} must not name another outbound")
    for key, value in items(settings):
        if key in ("bind_interface", "default_interface") or key == "auto_detect_interface" and value:
            raise ValueError(f"{key} would bind the core to an interface")
    if not settings["dns"]["servers"]:
        raise ValueError("dns.servers is empty")
    for server in settings["dns"]["servers"]:
        if server.get("type") in ("dhcp", "mdns"):
            raise ValueError(f"DNS type {server['type']} uses the local network instead of the SOCKS5 outbound")
        if server.get("detour") != proxy["tag"]:
            raise ValueError(f"DNS server {server.get('tag')} must use the SOCKS5 outbound as its detour")
    dns_hijacked_first(rules, tun.get("tag"))
    icmp_rejected_first(rules)
    name = tun["interface_name"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}", name):
        raise ValueError("invalid Linux TUN interface name")
    addresses = tun["address"]
    if isinstance(addresses, str):
        addresses = [addresses]
    address, = (ipaddress.IPv4Interface(item) for item in addresses)
    if proxy["type"] != "socks" or str(proxy.get("version", "5")) != "5":
        raise ValueError("route.final must select the SOCKS5 outbound")
    server = ipaddress.IPv4Address(proxy["server"])
    if server.is_unspecified or server.is_multicast or server.is_loopback or int(server) == 0xffffffff:
        raise ValueError("SOCKS5 server must be a reachable IPv4 unicast address")
    if server in address.network:
        raise ValueError("SOCKS5 server overlaps the TUN network")
    port = proxy["server_port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid SOCKS5 port")
    return name, str(address), str(server), port


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--set-proxy", nargs=2, metavar=("IPV4", "PORT"),
                        help="write the validated config with this SOCKS5 endpoint to stdout")
    choice.add_argument("--copy-to", type=Path, metavar="FILE",
                        help="also replace FILE with the bytes that were read and validated")
    args = parser.parse_args()
    try:
        if args.copy_to:
            if args.config.exists() and args.copy_to.exists() and os.path.samefile(
                    str(args.config), str(args.copy_to)):
                raise ValueError("--copy-to must not be the configuration itself")
            try:                # a copy from before must not outlive a configuration that fails
                args.copy_to.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                sys.exit(f"docker-tun: cannot write {args.copy_to}: {exc}")
        data = args.config.read_bytes()
        settings = json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys)
        if args.set_proxy:
            host, port = args.set_proxy
            if not re.fullmatch(r"[0-9]{1,5}", port):
                raise ValueError("SOCKS5 port must be a decimal integer from 1 to 65535")
            proxy_outbound(settings).update(server=host, server_port=int(port))
        values = runtime_settings(settings)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit(f"docker-tun: invalid {args.config}: {exc}")
    if args.copy_to:
        try:
            write_copy(args.copy_to, data)
        except OSError as exc:
            sys.exit(f"docker-tun: cannot write {args.copy_to}: {exc}")
    if args.set_proxy:
        print(json.dumps(settings, ensure_ascii=False, indent=2))
    else:
        print(*values)
