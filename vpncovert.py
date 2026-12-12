#!/usr/bin/env python3
"""Convert a mihomo/Clash YAML subscription to v2rayN share links.

Usage:
    pip install pyyaml
    python vpncovert.py path/to/subscription.yaml
    python vpncovert.py "https://your-subscription-url"
Outputs (both contain credentials, use a private working directory):
    v2rayn_links.txt               one share link per line
    v2rayn_subscription_base64.txt Base64 subscription content

Existing links are replaced only when at least one node converts. Each output
is replaced atomically, with mode 0600 on POSIX. Symlinks are refused.
"""
import base64
import ipaddress
import json
import os
import re
import stat
import sys
import tempfile
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError:
    sys.exit("Missing dependency: run  pip install pyyaml  first")


class SubscriptionLoader(yaml.SafeLoader):
    """Keep untagged credentials, IDs and names as written, including 00 and off.

    Retain nulls and YAML merge keys. Interpret flags and ports only in their
    respective fields, without changing the global SafeLoader.
    """
    yaml_implicit_resolvers = {
        key: [rule for rule in rules if rule[0] in ("tag:yaml.org,2002:null", "tag:yaml.org,2002:merge")]
        for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


def flag(node, key):
    value = node.get(key)
    if value is None:
        return False
    text = str(value).lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    raise ValueError(f"invalid flag {key}")


def required(node, key):
    value = node.get(key)
    if type(value) not in (str, int) or value == "":
        raise ValueError(f"missing or invalid {key}")
    return str(value)


def q(params):
    return urllib.parse.urlencode(
        {k: str(v) for k, v in params.items() if v is not None and v != "" and v is not False},
        quote_via=urllib.parse.quote,
    )


def port_number(value):
    if not re.fullmatch(r"[0-9]{1,5}", str(value)) or not 1 <= int(value) <= 65535:
        raise ValueError("missing or invalid port")
    return int(value)


def hopping_ports(value):
    """v2rayN stores Hysteria2 port hopping in the mport query field."""
    ranges = []
    for part in str(value).split(","):
        bounds = [port_number(bound.strip()) for bound in part.split("-")]
        if len(bounds) > 2 or bounds[0] > bounds[-1]:
            raise ValueError("invalid port range")
        ranges.append("-".join(map(str, bounds)))
    return ",".join(ranges)


def host_port(p, ports=None):
    server = p.get("server")
    if not isinstance(server, str):
        raise ValueError("missing or invalid server")
    server = server.strip()
    if ":" in server:
        address = server[1:-1] if server.startswith("[") and server.endswith("]") else server
        ipaddress.IPv6Address(address)
        server = f"[{address}]"
    elif not server or "[" in server or "]" in server:
        raise ValueError("invalid server")
    if re.search(r"[\s\x00-\x1f\x7f/@?#\\%]", server):
        raise ValueError("invalid server")
    # mihomo ignores port when hopping is enabled. Keep the fallback in that set.
    port = re.split("[,-]", ports)[0] if ports else p.get("port")
    return f"{server}:{port_number(port)}"


def alpn(p):
    value = p.get("alpn")
    return ",".join(value) if isinstance(value, list) else value


def transport_params(p):
    net = p.get("network") or "tcp"
    params = {"type": net}
    if net == "ws":
        ws = p.get("ws-opts") or {}
        params["path"] = ws.get("path", "/")
        headers = ws.get("headers") or {}
        params["host"] = headers.get("Host") or headers.get("host")
    elif net == "grpc":
        grpc = p.get("grpc-opts") or {}
        params["serviceName"] = grpc.get("grpc-service-name")
    elif net == "h2":
        h2 = p.get("h2-opts") or {}
        params["path"] = h2.get("path", "/")
        hosts = h2.get("host") or []
        if isinstance(hosts, str):
            hosts = [hosts]
        if not isinstance(hosts, list):
            raise ValueError("invalid h2-opts.host")
        params["host"] = hosts[0] if hosts else None
    elif net == "xhttp":
        xh = p.get("xhttp-opts") or {}
        params["path"] = xh.get("path", "/")
        params["host"] = xh.get("host")
        params["mode"] = xh.get("mode")
    return params


def tls_params(p, params):
    reality = p.get("reality-opts") or {}
    if reality:
        params["security"] = "reality"
        params["pbk"] = reality.get("public-key")
        params["sid"] = reality.get("short-id")
    elif flag(p, "tls"):
        params["security"] = "tls"
    else:
        params["security"] = "none"
    params["sni"] = p.get("servername") or p.get("sni")
    params["fp"] = p.get("client-fingerprint")
    params["alpn"] = alpn(p)
    if flag(p, "skip-cert-verify"):
        params["allowInsecure"] = "1"
        params["insecure"] = "1"
    return params


def ss_plugin(p):
    if not p.get("plugin"):
        return ""

    def escape(value):
        return re.sub(r"([\\:;=])", r"\\\1", str(value))

    plugin = p["plugin"]
    opts = p.get("plugin-opts") or {}
    if plugin in ("obfs", "simple-obfs"):
        plugin = "obfs-local"
        opts = {"obfs": required(opts, "mode"), "obfs-host": opts.get("host")}
    parts = [escape(plugin)]
    for key, value in opts.items():
        if plugin == "v2ray-plugin" and key in ("tls", "mux"):
            if flag(opts, key):
                parts.append(key)
        elif value is not None:
            parts.append(f"{escape(key)}={escape(value)}")
    return "/?plugin=" + urllib.parse.quote(";".join(parts), safe="")


def convert(p):
    t = required(p, "type").lower()
    ports = None
    if t in ("hysteria2", "hy2") and p.get("ports") not in (None, ""):
        ports = hopping_ports(p["ports"])
    hp = host_port(p, ports)
    label = str(p.get("name") or "node")
    nm = urllib.parse.quote(label, safe="")

    if t == "ss":
        credentials = f"{required(p, 'cipher')}:{required(p, 'password')}"
        userinfo = base64.urlsafe_b64encode(credentials.encode()).decode().rstrip("=")
        return f"ss://{userinfo}@{hp}{ss_plugin(p)}#{nm}"

    if t == "vmess":
        transport = transport_params(p)
        server = p["server"].strip()
        if server.startswith("[") and server.endswith("]"):
            server = server[1:-1]
        obj = {
            "v": "2", "ps": label, "add": server,
            "port": str(port_number(p.get("port"))), "id": required(p, "uuid"),
            "aid": str(p.get("alterId") or 0), "scy": p.get("cipher", "auto"),
            "net": transport["type"], "type": transport.get("mode") or "none",
            "host": transport.get("host") or "",
            "path": transport.get("path") or transport.get("serviceName") or "",
            "tls": "tls" if flag(p, "tls") else "",
            "sni": p.get("servername") or p.get("sni") or "",
            "alpn": alpn(p) or "",
            "fp": p.get("client-fingerprint") or "",
        }
        if flag(p, "skip-cert-verify"):
            obj["insecure"] = "1"
        return "vmess://" + base64.b64encode(json.dumps(obj).encode()).decode()

    if t == "vless":
        params = {"encryption": "none", "flow": p.get("flow"), **transport_params(p)}
        uuid = urllib.parse.quote(required(p, "uuid"), safe="")
        return f"vless://{uuid}@{hp}?{q(tls_params(p, params))}#{nm}"

    if t == "trojan":
        params = tls_params(p, transport_params(p))
        if params["security"] == "none":
            params["security"] = "tls"
        pwd = urllib.parse.quote(required(p, "password"), safe="")
        return f"trojan://{pwd}@{hp}?{q(params)}#{nm}"

    if t in ("hysteria2", "hy2"):
        params = {"sni": p.get("sni") or p.get("servername"), "mport": ports}
        if flag(p, "skip-cert-verify"):
            params["insecure"] = "1"
        if p.get("obfs"):
            params["obfs"] = p["obfs"]
            params["obfs-password"] = required(p, "obfs-password")
        params["alpn"] = alpn(p)
        pwd = urllib.parse.quote(required(p, "password"), safe="")
        return f"hysteria2://{pwd}@{hp}?{q(params)}#{nm}"

    if t == "tuic":
        if p.get("token"):
            raise ValueError("unsupported TUIC v4 token")
        params = {
            "congestion_control": p.get("congestion-controller"),
            "udp_relay_mode": p.get("udp-relay-mode"),
            "sni": p.get("sni") or p.get("servername"),
            "alpn": alpn(p),
        }
        if flag(p, "skip-cert-verify"):
            params["allow_insecure"] = "1"
        uuid = urllib.parse.quote(required(p, "uuid"), safe="")
        pwd = urllib.parse.quote(required(p, "password"), safe="")
        return f"tuic://{uuid}:{pwd}@{hp}?{q(params)}#{nm}"

    if t == "anytls":
        params = {"security": "tls", "sni": p.get("sni") or p.get("servername")}
        params["alpn"] = alpn(p)
        params["fp"] = p.get("client-fingerprint")
        if flag(p, "skip-cert-verify"):
            params["insecure"] = "1"
            params["allowInsecure"] = "1"
        pwd = urllib.parse.quote(required(p, "password"), safe="")
        return f"anytls://{pwd}@{hp}?{q(params)}#{nm}"

    if t in ("socks5", "http", "https"):
        scheme = "socks" if t == "socks5" else t
        if flag(p, "tls"):
            if t == "socks5":
                raise ValueError("unsupported SOCKS5 over TLS")
            scheme = "https"
        auth = ""
        if p.get("username") not in (None, ""):
            auth = urllib.parse.quote(required(p, "username"), safe="")
            if p.get("password") not in (None, ""):
                auth += ":" + urllib.parse.quote(required(p, "password"), safe="")
            auth += "@"
        elif p.get("password") not in (None, ""):
            raise ValueError("password without username")
        return f"{scheme}://{auth}{hp}#{nm}"

    return None


def write_outputs(links):
    data = "\n".join(links).encode()
    files = {
        "v2rayn_links.txt": data + b"\n",
        "v2rayn_subscription_base64.txt": base64.b64encode(data) + b"\n",
    }
    staged = {}
    try:
        for path, contents in files.items():
            try:
                mode = os.lstat(path).st_mode
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(mode):
                    raise OSError(f"refusing a symlink or non-regular output file: {path}")
            fd, temporary = tempfile.mkstemp(prefix=f".{path}-", dir=".")
            staged[path] = temporary
            with os.fdopen(fd, "wb") as output:
                if os.name == "posix":
                    os.fchmod(output.fileno(), 0o600)
                output.write(contents)
        # A symlink swapped in after lstat is replaced without touching its target.
        for path in files:
            os.replace(staged[path], path)
            del staged[path]
    finally:
        for temporary in staged.values():
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    source = sys.argv[1]
    try:
        if source.startswith(("http://", "https://")):
            req = urllib.request.Request(source, headers={"User-Agent": "clash.meta"})
            with urllib.request.urlopen(req, timeout=30) as response:
                text = response.read().decode("utf-8")
        else:
            with open(source, encoding="utf-8") as f:
                text = f.read()
    except (OSError, ValueError):
        sys.exit("Could not read the UTF-8 subscription.")

    try:
        data = yaml.load(text, Loader=SubscriptionLoader)
    except (yaml.YAMLError, RecursionError, ValueError, LookupError, AttributeError, TypeError, OverflowError):
        # PyYAML exceptions can include a source line containing credentials.
        sys.exit("Invalid YAML subscription.")
    if not isinstance(data, dict) or not isinstance(data.get("proxies"), list):
        sys.exit("Expected a Clash YAML mapping with a proxies list.")

    links, skipped = [], []
    for index, p in enumerate(data["proxies"], 1):
        try:
            link = convert(p) if isinstance(p, dict) else None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            link = None
        if link:
            links.append(link)
        else:
            skipped.append(str(index))

    if skipped:
        print("Skipped invalid or unsupported proxies at positions " + ", ".join(skipped), file=sys.stderr)
    if not links:
        sys.exit("No convertible nodes. Existing output files were left unchanged.")
    try:
        write_outputs(links)
    except OSError as error:
        sys.exit(f"Could not write subscription: {error}")
    print(f"Converted {len(links)} nodes -> v2rayn_links.txt / v2rayn_subscription_base64.txt")


if __name__ == "__main__":
    main()
