"""Read the IPv4 TUN and SOCKS5 settings shared by startup and diagnostics."""

import argparse
import ipaddress
import json
import re
import sys
from pathlib import Path


def read_config(path):
    settings = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(settings, dict):
        raise ValueError("configuration must be a JSON object")
    tun, = (item for item in settings["inbounds"] if item.get("type") == "tun")
    outbound_tag = settings["route"]["final"]
    proxy, = (item for item in settings["outbounds"] if item.get("tag") == outbound_tag)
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
    args = parser.parse_args()
    try:
        print(*read_config(args.config))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.exit(f"docker-tun: invalid {args.config}: {exc}")
