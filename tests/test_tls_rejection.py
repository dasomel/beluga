#!/usr/bin/env python3
"""#47: expired, wrong-hostname and untrusted-CA certificates are refused by the TLS clients this repository
uses. Offline: throwaway certificates in a temp dir, a TLS listener on 127.0.0.1, no cluster.

Clients: curl --cacert (live tests), scripts/common/live_checks.request_token with a
create_default_context(cafile=...) context (live checks), scripts/api_extract._tls_context (with the
test CA added) and Node fetch with NODE_EXTRA_CA_CERTS (Manager OIDC/JWKS). Third-party components
(APISIX, Keycloak, Trino, Kafka, ...) are not exercised.
"""
import contextlib
import http.server
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/common")]
import api_extract  # noqa: E402
import live_checks  # noqa: E402

PAST = ("20200101000000Z", "20200102000000Z")
CURRENT = ("20200101000000Z", "20491231235959Z")
CA_CONFIG = """[ca]
default_ca = test
[test]
database = index.txt
new_certs_dir = .
serial = serial
default_md = sha256
policy = any
unique_subject = no
[any]
commonName = supplied
[leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:{san}
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
[root]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[req]
distinguished_name = dn
[dn]
"""
NODE_FETCH = """
fetch(process.argv[1], { redirect: "error", signal: AbortSignal.timeout(10000) })
  .then(async (r) => { await r.text(); console.log("OK"); })
  .catch((e) => console.log(e.cause?.code ?? e.name));
"""


def openssl(directory, *args):
    subprocess.run(["openssl", *args], cwd=directory, check=True, capture_output=True, timeout=60)


def authority(directory, name):
    (directory / "ca.cnf").write_text(CA_CONFIG.format(san="unused"))
    openssl(directory, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={name}",
            "-config", "ca.cnf", "-extensions", "root", "-keyout", f"{name}.key", "-out", f"{name}.crt")


def leaf(directory, name, ca, san, validity):
    (directory / "ca.cnf").write_text(CA_CONFIG.format(san=san))
    (directory / "index.txt").write_text("")
    (directory / "serial").write_text("01\n")
    openssl(directory, "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={name}", "-config", "ca.cnf",
            "-keyout", f"{name}.key", "-out", f"{name}.csr")
    openssl(directory, "ca", "-batch", "-notext", "-config", "ca.cnf", "-extensions", "leaf", "-cert",
            f"{ca}.crt", "-keyfile", f"{ca}.key", "-startdate", validity[0], "-enddate", validity[1],
            "-in", f"{name}.csr", "-out", f"{name}.crt")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"access_token": "served"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.do_GET()

    def log_message(self, *args):
        pass


class TlsServer(http.server.ThreadingHTTPServer):
    def __init__(self, context):
        super().__init__(("127.0.0.1", 0), Handler)
        self.context = context

    def finish_request(self, request, client_address):
        request.settimeout(10)
        with self.context.wrap_socket(request, server_side=True) as tls:
            super().finish_request(tls, client_address)

    def handle_error(self, request, client_address):
        pass  # a client refusing the certificate is the expected outcome


@contextlib.contextmanager
def serving(directory, name):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / f"{name}.crt", directory / f"{name}.key")
    server = TlsServer(context)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


# Each client returns "OK" or the reason it refused the server.
# Substrings of curl's stderr (the OpenSSL/LibreSSL verify strings and curl's own hostname message).
CURL_REASONS = ("certificate has expired", "no alternative certificate subject name matches",
                "unable to get local issuer certificate")
def curl(port, ca, *extra):
    result = subprocess.run(["curl", "-sS", "--noproxy", "*", "--max-time", "10", "--resolve",
                             f"localhost:{port}:127.0.0.1", "--cacert", str(ca), "-o", os.devnull, *extra,
                             f"https://localhost:{port}/"], capture_output=True, text=True, timeout=30)
    if result.returncode == 0:
        return "OK"
    reason = next((r for r in CURL_REASONS if r in result.stderr), result.stderr.strip())
    return f"curl {result.returncode}: {reason}"


def refusal(call):
    try:
        call()
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            return f"verify {exc.reason.verify_code}"
        return f"other {exc.reason}"
    return "OK"


def live_check_client(port, ca):
    context = ssl.create_default_context(cafile=str(ca))
    return refusal(lambda: live_checks.request_token(f"https://localhost:{port}/", {"a": "b"}, context))


def api_extract_client(port, ca):
    context = api_extract._tls_context()
    context.load_verify_locations(cafile=str(ca))  # its settings, plus the throwaway CA as a trust anchor
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPSHandler(context=context))
    return refusal(lambda: opener.open(f"https://localhost:{port}/", timeout=10).read())


def node_client(port, ca):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NODE_", "SSL_CERT"))}
    env.update(NODE_EXTRA_CA_CERTS=str(ca), NODE_OPTIONS="--dns-result-order=ipv4first")
    result = subprocess.run([shutil.which("node") or "node", "-e", NODE_FETCH, f"https://localhost:{port}/"],
                            env=env, capture_output=True, text=True, check=True, timeout=30)
    return result.stdout.strip()


CLIENTS = {"curl": curl, "live_checks": live_check_client, "api_extract": api_extract_client, "node": node_client}
# Server certificate -> what each client must answer. Exact reasons, so a dead or broken listener cannot pass.
EXPECTED = {
    "good": {"curl": {"OK"}, "live_checks": {"OK"}, "api_extract": {"OK"}, "node": {"OK"}},
    "expired": {"curl": {"curl 60: certificate has expired"}, "live_checks": {"verify 10"}, "api_extract": {"verify 10"},
                "node": {"CERT_HAS_EXPIRED"}},
    "wrong-hostname": {"curl": {"curl 60: no alternative certificate subject name matches"}, "live_checks": {"verify 62"}, "api_extract": {"verify 62"},
                       "node": {"ERR_TLS_CERT_ALTNAME_INVALID"}},
    "untrusted-ca": {"curl": {"curl 60: unable to get local issuer certificate"},
                     "live_checks": {"verify 19", "verify 20", "verify 21"},
                     "api_extract": {"verify 19", "verify 20", "verify 21"},
                     "node": {"UNABLE_TO_VERIFY_LEAF_SIGNATURE", "UNABLE_TO_GET_ISSUER_CERT_LOCALLY",
                              "SELF_SIGNED_CERT_IN_CHAIN"}},
}


class TlsRejectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        environment = mock.patch.dict(os.environ)  # restored after the class
        environment.start()
        cls.addClassCleanup(environment.stop)
        for name in [k for k in os.environ if k.lower().endswith("_proxy")]:
            del os.environ[name]
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = "*"  # also skips the macOS system proxy
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.directory = Path(temp.name)
        authority(cls.directory, "trusted")
        authority(cls.directory, "rogue")
        leaf(cls.directory, "good", "trusted", "localhost", CURRENT)
        leaf(cls.directory, "expired", "trusted", "localhost", PAST)
        leaf(cls.directory, "wrong-hostname", "trusted", "other.beluga.test", CURRENT)
        leaf(cls.directory, "untrusted-ca", "rogue", "localhost", CURRENT)

    def check(self, certificate):
        ca = self.directory / "trusted.crt"
        with serving(self.directory, certificate) as port:
            # The listener really serves this certificate: with verification off the request succeeds.
            self.assertEqual(curl(port, ca, "--insecure"), "OK")
            for name, client in CLIENTS.items():
                with self.subTest(certificate=certificate, client=name):
                    self.assertIn(client(port, ca), EXPECTED[certificate][name])

    def test_positive_control(self):
        self.check("good")

    def test_expired_certificate_is_refused(self):
        self.check("expired")

    def test_wrong_hostname_is_refused(self):
        self.check("wrong-hostname")

    def test_untrusted_ca_is_refused(self):
        self.check("untrusted-ca")


if __name__ == "__main__":
    unittest.main()
