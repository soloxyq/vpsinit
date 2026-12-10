#!/usr/bin/env python3
"""Convert a mihomo/Clash YAML subscription to v2rayN share links.

Runs locally so subscription credentials never leave your machine.
Usage:
    pip install pyyaml
    python vpncovert.py "https://your-subscription-url"
Outputs:
    v2rayn_links.txt              one share link per line (import from clipboard/file)
    v2rayn_subscription_base64.txt base64 subscription content
"""
import base64
import json
import sys
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError:
    sys.exit("Missing dependency: run  pip install pyyaml  first")


def q(params):
    return urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "", False)})


def host_port(p):
    server = str(p.get("server", "")).strip()
    if ":" in server and not server.startswith("["):
        server = f"[{server}]"
    return f"{server}:{p.get('port')}"


def name(p):
    return urllib.parse.quote(str(p.get("name", "node")), safe="")


def transport_params(p, params):
    net = p.get("network") or "tcp"
    params["type"] = net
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
    elif p.get("tls"):
        params["security"] = "tls"
    else:
        params["security"] = "none"
    params["sni"] = p.get("servername") or p.get("sni")
    params["fp"] = p.get("client-fingerprint")
    alpn = p.get("alpn")
    if isinstance(alpn, list):
        params["alpn"] = ",".join(alpn)
    elif alpn:
        params["alpn"] = alpn
    if p.get("skip-cert-verify"):
        params["allowInsecure"] = "1"
    return params


def convert(p):
    t = str(p.get("type", "")).lower()
    hp = host_port(p)
    nm = name(p)

    if t == "ss":
        userinfo = base64.urlsafe_b64encode(
            f"{p.get('cipher')}:{p.get('password')}".encode()
        ).decode().rstrip("=")
        plugin = ""
        if p.get("plugin"):
            opts = p.get("plugin-opts") or {}
            plugin = "?plugin=" + urllib.parse.quote(
                str(p["plugin"]) + "".join(f";{k}={v}" for k, v in opts.items()), safe=""
            )
        return f"ss://{userinfo}@{hp}{plugin}#{nm}"

    if t == "vmess":
        net = p.get("network") or "tcp"
        ws = p.get("ws-opts") or {}
        headers = ws.get("headers") or {}
        grpc = p.get("grpc-opts") or {}
        obj = {
            "v": "2", "ps": p.get("name", "node"), "add": p.get("server"),
            "port": str(p.get("port")), "id": p.get("uuid"),
            "aid": str(p.get("alterId", 0)), "scy": p.get("cipher", "auto"),
            "net": net, "type": "none",
            "host": headers.get("Host") or headers.get("host") or "",
            "path": ws.get("path", "") if net == "ws" else grpc.get("grpc-service-name", ""),
            "tls": "tls" if p.get("tls") else "",
            "sni": p.get("servername") or p.get("sni") or "",
            "alpn": ",".join(p["alpn"]) if isinstance(p.get("alpn"), list) else (p.get("alpn") or ""),
            "fp": p.get("client-fingerprint") or "",
        }
        return "vmess://" + base64.b64encode(json.dumps(obj).encode()).decode()

    if t == "vless":
        params = {"encryption": "none", "flow": p.get("flow")}
        params = tls_params(p, transport_params(p, params))
        return f"vless://{p.get('uuid')}@{hp}?{q(params)}#{nm}"

    if t == "trojan":
        params = tls_params(p, transport_params(p, {}))
        if params.get("security") == "none":
            params["security"] = "tls"
        pwd = urllib.parse.quote(str(p.get("password", "")), safe="")
        return f"trojan://{pwd}@{hp}?{q(params)}#{nm}"

    if t in ("hysteria2", "hy2"):
        params = {"sni": p.get("sni") or p.get("servername")}
        if p.get("skip-cert-verify"):
            params["insecure"] = "1"
        if p.get("obfs"):
            params["obfs"] = p["obfs"]
            params["obfs-password"] = p.get("obfs-password")
        alpn = p.get("alpn")
        params["alpn"] = ",".join(alpn) if isinstance(alpn, list) else alpn
        pwd = urllib.parse.quote(str(p.get("password", "")), safe="")
        return f"hysteria2://{pwd}@{hp}?{q(params)}#{nm}"

    if t == "tuic":
        params = {
            "congestion_control": p.get("congestion-controller"),
            "udp_relay_mode": p.get("udp-relay-mode"),
            "sni": p.get("sni") or p.get("servername"),
        }
        alpn = p.get("alpn")
        params["alpn"] = ",".join(alpn) if isinstance(alpn, list) else alpn
        if p.get("skip-cert-verify"):
            params["allow_insecure"] = "1"
        pwd = urllib.parse.quote(str(p.get("password", "")), safe="")
        return f"tuic://{p.get('uuid')}:{pwd}@{hp}?{q(params)}#{nm}"

    if t == "anytls":
        # Same keys v2rayN itself exports for anytls; AnyTLS always runs over TLS.
        params = {"security": "tls", "sni": p.get("sni") or p.get("servername")}
        alpn = p.get("alpn")
        params["alpn"] = ",".join(alpn) if isinstance(alpn, list) else alpn
        params["fp"] = p.get("client-fingerprint")
        if p.get("skip-cert-verify"):
            # insecure: anytls URI scheme, v2rayN >= 7.16; allowInsecure: v2rayN < 7.24.5
            params["insecure"] = "1"
            params["allowInsecure"] = "1"
        pwd = urllib.parse.quote(str(p.get("password", "")), safe="")
        return f"anytls://{pwd}@{hp}?{q(params)}#{nm}"

    if t in ("socks5", "http", "https"):
        scheme = "socks" if t == "socks5" else t
        auth = ""
        if p.get("username"):
            auth = urllib.parse.quote(str(p["username"]), safe="")
            if p.get("password"):
                auth += ":" + urllib.parse.quote(str(p["password"]), safe="")
            auth += "@"
        return f"{scheme}://{auth}{hp}#{nm}"

    return None


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    source = sys.argv[1]
    if source.startswith("http://") or source.startswith("https://"):
        req = urllib.request.Request(source, headers={"User-Agent": "clash.meta"})
        text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    else:
        with open(source, encoding="utf-8") as f:
            text = f.read()

    data = yaml.safe_load(text) or {}
    proxies = data.get("proxies") or []
    links, skipped = [], []
    for p in proxies:
        try:
            link = convert(p)
        except Exception:
            link = None
        if link:
            links.append(link)
        else:
            skipped.append(f"{p.get('name')} ({p.get('type')})")

    with open("v2rayn_links.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(links) + "\n")
    with open("v2rayn_subscription_base64.txt", "w", encoding="utf-8") as f:
        f.write(base64.b64encode(("\n".join(links)).encode()).decode() + "\n")

    print(f"Converted {len(links)} nodes -> v2rayn_links.txt / v2rayn_subscription_base64.txt")
    if skipped:
        print("Skipped (unsupported):", ", ".join(skipped))


if __name__ == "__main__":
    main()
