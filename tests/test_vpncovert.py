"""Offline link and output safety checks for vpncovert.py."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).resolve().parents[1] / "vpncovert.py"
spec = importlib.util.spec_from_file_location("vpncovert", SCRIPT)
vpn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vpn)

NODE = {"server": "example.org", "port": 443}
GOOD = "proxies: [{type: anytls, server: example.org, port: 443, password: secret}]"


class LinkTests(unittest.TestCase):
    def test_query_keeps_zero_and_encodes_spaces(self):
        self.assertEqual(vpn.q({"x": 0, "y": None, "s": "", "b": False, "path": "/a b+"}),
                         "x=0&path=%2Fa%20b%2B")

    def test_vless_and_trojan(self):
        for protocol in ("vless", "trojan"):
            for hosts in ("host.example", ["host.example", "second.example"]):
                link = vpn.convert(dict(NODE, type=protocol, uuid="x/y?z#@", password="x/y?z#@",
                                        network="h2", **{"h2-opts": {"host": hosts}, "skip-cert-verify": True}))
                parsed = urlsplit(link)
                self.assertEqual(parsed.username, "x%2Fy%3Fz%23%40")
                self.assertEqual(parsed.hostname, "example.org")
                query = parse_qs(parsed.query)
                self.assertEqual(query["host"], ["host.example"])
                self.assertEqual(query["allowInsecure"], ["1"])
                self.assertEqual(query["insecure"], ["1"])

    def test_vmess_transport_and_tls(self):
        for net in ("ws", "h2", "xhttp", "grpc"):
            opts = {"ws": {"headers": {"Host": "test"}, "path": "/a b"},
                    "h2": {"host": ["test"], "path": "/a b"},
                    "xhttp": {"host": "test", "path": "/a b", "mode": "auto"},
                    "grpc": {"grpc-service-name": "/a b"}}[net]
            link = vpn.convert(dict(NODE, type="vmess", uuid="id", network=net, tls=True,
                                    **{net + "-opts": opts, "skip-cert-verify": True}))
            data = json.loads(base64.b64decode(link.split("://")[1]))
            self.assertEqual(data["host"], "test" if net != "grpc" else "")
            self.assertEqual(data["path"], "/a b")
            self.assertEqual(data["type"], "auto" if net == "xhttp" else "none")
            self.assertEqual((data["tls"], data["insecure"]), ("tls", "1"))

    def test_vmess_normalizes_ipv6_and_null_alter_id(self):
        link = vpn.convert(dict(NODE, type="vmess", server="[2001:db8::1]", alterId=None,
                                uuid="id"))
        data = json.loads(base64.b64decode(link.split("://")[1]))
        self.assertEqual((data["add"], data["aid"]), ("2001:db8::1", "0"))

    def test_ss_plugin(self):
        p = dict(NODE, type="ss", password="pass", cipher="aes-128-gcm")
        for plugin, opts, expected in (
            ("obfs", {"mode": "http", "host": "foo.example"}, "obfs-local;obfs=http;obfs-host=foo.example"),
            ("v2ray-plugin", {"tls": True, "mux": False, "path": "/a;b=c"}, r"v2ray-plugin;tls;path=/a\;b\=c"),
        ):
            link = vpn.convert(dict(p, plugin=plugin, **{"plugin-opts": opts}))
            self.assertIn("/?plugin=", link)
            self.assertEqual(parse_qs(urlsplit(link).query)["plugin"], [expected])

    def test_hysteria2_hopping_and_ipv6(self):
        p = dict(type="hy2", server="2001:db8::1", ports="443-555, 700", password="pwd",
                 obfs="salamander", **{"obfs-password": "a b"})
        for port in (None, 8888):
            link = vpn.convert(dict(p, port=port))
            parsed = urlsplit(link)
            self.assertEqual(parsed.hostname, p["server"])
            self.assertEqual(parsed.port, 443)
            self.assertIn("obfs-password=a%20b", link)
            self.assertEqual(parse_qs(parsed.query)["mport"], ["443-555,700"])

    def test_socks_and_http(self):
        for protocol, tls, scheme in (("socks5", False, "socks"), ("http", False, "http"),
                                      ("http", True, "https"), ("https", False, "https")):
            link = vpn.convert(dict(NODE, type=protocol, tls=tls, username="abc", password="p@ss"))
            self.assertEqual(link, f"{scheme}://abc:p%40ss@example.org:443#node")

    def test_invalid_nodes(self):
        for node in (dict(type="tuic", token="v4"), dict(type="tuic", uuid="id", password=None),
                     dict(type="vmess"), dict(type="vless"), dict(type="ss", cipher="aes-128-gcm"),
                     dict(type="hy2", ports="10-2", password="p"), dict(type="anytls", password=None),
                     dict(type="trojan", password="p", server="malformed#host"),
                     dict(type="http", port=0), dict(type="http", port=65536), dict(type="http", port=True),
                     dict(type="socks5", tls=True)):
            with self.subTest(node=node), self.assertRaises(ValueError):
                vpn.convert({**NODE, **node})


class OutputTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.plain = self.directory / "v2rayn_links.txt"
        self.encoded = self.directory / "v2rayn_subscription_base64.txt"

    def invoke(self, yaml, success=True):
        source = self.directory / "input.yaml"
        source.write_text(yaml, encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), source], cwd=self.directory,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def test_yaml_text_and_flags(self):
        self.invoke("""defaults: &defaults {type: anytls, server: example.org, port: 443, skip-cert-verify: false}
proxies:
  - {<<: *defaults, password: off}
  - {<<: *defaults, password: no}
  - {<<: *defaults, password: 0123}
  - {<<: *defaults, password: 12:34}
  - {<<: *defaults, password: true}
  - {<<: *defaults, type: vless, uuid: abc, reality-opts: {public-key: key, short-id: 00}}
  - {<<: *defaults, type: vless, uuid: abc, reality-opts: {public-key: key, short-id: 0123}}
  - {<<: *defaults, type: http, tls: false}
  - {<<: *defaults, type: http, tls: true}
""")
        links = self.plain.read_text().splitlines()
        self.assertEqual([urlsplit(link).username for link in links[:5]], ["off", "no", "0123", "12%3A34", "true"])
        self.assertFalse(any("insecure" in link.lower() for link in links))
        self.assertIn("sid=00", links[5])
        self.assertIn("sid=0123", links[6])
        self.assertEqual([urlsplit(link).scheme for link in links[7:]], ["http", "https"])
        self.assertEqual(base64.b64decode(self.encoded.read_bytes()).decode().splitlines(), links)

    def test_malformed_entries_are_skipped(self):
        result = self.invoke("""proxies:
  - null
  - not-a-mapping
  - {type: trojan, password: null, port: 443, server: example.org}
  - {type: anytls, password: secret, port: 8443, server: example.org}
""")
        self.assertIn("1, 2, 3", result.stderr)
        self.assertEqual(self.plain.read_text().splitlines(), ["anytls://secret@example.org:8443?security=tls#node"])

    def test_bad_input_preserves_existing_output_without_echoing_credentials(self):
        self.invoke(GOOD)
        prior = [f.read_bytes() for f in (self.plain, self.encoded)]
        for text in ("YWJjZA==", "proxies: null", "proxies: {}", "proxies: [", "proxies: []",
                     "!!bool secret", '!!int ""', "!!timestamp secret",
                     "proxies: [{type: trojan, name: secret}]", "proxies: [!!python/object:secret {}]"):
            with self.subTest(text=text):
                result = self.invoke(text, success=False)
                self.assertNotIn("secret", result.stderr)
                self.assertEqual([f.read_bytes() for f in (self.plain, self.encoded)], prior)

    @unittest.skipUnless(os.name == "posix", "POSIX modes and links")
    def test_private_file_replaces_existing_inode_under_permissive_umask(self):
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.plain.write_text("old")
        other = self.directory / "old-link"
        os.link(self.plain, other)
        self.invoke(GOOD)
        self.assertEqual(other.read_text(), "old")
        for path in (self.plain, self.encoded):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_refuses_either_symlink_including_dangling_and_cleans_up(self):
        target = self.directory / "victim"
        for path, sibling in ((self.encoded, self.plain), (self.plain, self.encoded)):
            sibling.write_text("old")
            path.symlink_to(target)
            for exists in (False, True):
                if exists:
                    target.write_text("old")
                result = self.invoke(GOOD, success=False)
                self.assertIn("symlink", result.stderr)
                self.assertTrue(path.is_symlink())
                self.assertEqual(sibling.read_text(), "old")
                self.assertEqual(list(self.directory.glob(".v2rayn*")), [])
                if exists:
                    self.assertEqual(target.read_text(), "old")
                    target.unlink()
                else:
                    self.assertFalse(target.exists())
            sibling.unlink()
            path.unlink()


if __name__ == "__main__":
    unittest.main()
