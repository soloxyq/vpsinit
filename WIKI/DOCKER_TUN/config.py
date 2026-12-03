"""Read the IPv4 TUN and SOCKS5 settings shared by startup and diagnostics."""

import argparse
import ipaddress
import json
import re
import sys
from pathlib import Path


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


def runtime_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError("configuration must be a JSON object")
    tun, = (item for item in settings["inbounds"] if item.get("type") == "tun")
    proxy = proxy_outbound(settings)
    rules = settings["route"]["rules"]
    # What sing-box check accepts but this deployment cannot work without.
    if tun.get("auto_route"):
        raise ValueError("auto_route must stay off: policy.py owns the rules and table 2022")
    # The core sends nothing itself but to the upstream: any other outbound would be a way out of
    # the policy's sight, and one bound to an interface takes the kernel's on-link path past table 2022.
    if settings["outbounds"] != [proxy]:
        raise ValueError("the SOCKS5 outbound must be the only outbound")
    if settings.get("endpoints"):       # WireGuard or Tailscale: they connect by themselves
        raise ValueError("endpoints are not part of this deployment")
    for rule in rules:
        if rule.get("outbound", proxy["tag"]) != proxy["tag"]:
            raise ValueError(f"route rule {rule} must not name another outbound")
    for key, value in items(settings):
        if key in ("bind_interface", "default_interface") or key == "auto_detect_interface" and value:
            raise ValueError(f"{key} would bind the core to an interface")
    if not settings["dns"]["servers"]:
        raise ValueError("dns.servers is empty")
    for server in settings["dns"]["servers"]:
        if server.get("detour") != proxy["tag"]:
            raise ValueError(f"DNS server {server.get('tag')} must use the SOCKS5 outbound as its detour")
    ports = [rule.get("port") for rule in rules if rule.get("action") == "hijack-dns"]
    if not any(53 in listed(port) for port in ports):
        raise ValueError("no route rule hijacks DNS on port 53")
    if not any(rule.get("action") == "reject" and "icmp" in listed(rule.get("network")) for rule in rules):
        raise ValueError("no route rule rejects ICMP, which SOCKS5 cannot carry")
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
    parser.add_argument("--set-proxy", nargs=2, metavar=("IPV4", "PORT"),
                        help="write the validated config with this SOCKS5 endpoint to stdout")
    args = parser.parse_args()
    try:
        settings = json.loads(args.config.read_text(encoding="utf-8"))
        if args.set_proxy:
            host, port = args.set_proxy
            if not re.fullmatch(r"[0-9]{1,5}", port):
                raise ValueError("SOCKS5 port must be a decimal integer from 1 to 65535")
            proxy_outbound(settings).update(server=host, server_port=int(port))
        values = runtime_settings(settings)
        if args.set_proxy:
            print(json.dumps(settings, ensure_ascii=False, indent=2))
        else:
            print(*values)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit(f"docker-tun: invalid {args.config}: {exc}")
