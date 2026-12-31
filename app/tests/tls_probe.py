"""Helper for test_kitedesktop.TlsTests (run as its own process: Twisted's
reactor runs once per process, and the tests block the network in theirs).

Starts local TLS servers on 127.0.0.1 with throw-away certificates and connects
to each with kitechart.tls.tick_tls(), the options the live-tick websocket
uses. Prints JSON: {case: what the server received}. Nothing leaves this PC."""

import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography import x509                                   # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec        # noqa: E402
from cryptography.x509.oid import NameOID                       # noqa: E402
from twisted.internet import protocol, reactor, ssl             # noqa: E402

from kitechart.tls import tick_tls                              # noqa: E402

SECRET = b"GET /?api_key=K&access_token=SECRET HTTP/1.1\r\n\r\n"


def self_signed(host: str) -> bytes:
    """Certificate + key (PEM) for `host`, signed by itself, like a fake server's."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


class Sink(protocol.Protocol):
    def dataReceived(self, data):
        self.factory.got.append(data)


class Sender(protocol.Protocol):
    def connectionMade(self):
        self.transport.write(SECRET)   # sent only once the certificate checks out


results = {}
pending = []


def case(name: str, server_host: str, client_options_for) -> None:
    pem = self_signed(server_host)
    sf = protocol.ServerFactory()
    sf.protocol, sf.got = Sink, []
    port = reactor.listenSSL(0, sf, ssl.PrivateCertificate.loadPEM(pem).options(),
                             interface="127.0.0.1").getHost().port
    cf = protocol.ClientFactory()
    cf.protocol = Sender
    reactor.connectSSL("127.0.0.1", port, cf, client_options_for(pem))
    pending.append((name, sf))


trusted = lambda pem: ssl.Certificate.loadPEM(pem)   # noqa: E731
# 1. a fake ws.kite.trade with its own certificate (an attacker on the network)
case("impostor", "ws.kite.trade", lambda pem: tick_tls("ws.kite.trade"))
# 2. the same, but its certificate is trusted: the connection must work
case("trusted", "ws.kite.trade", lambda pem: tick_tls("ws.kite.trade", trusted(pem)))
# 3. a trusted certificate for another name
case("wrong_name", "evil.example", lambda pem: tick_tls("ws.kite.trade", trusted(pem)))


def finish():
    for name, sf in pending:
        results[name] = b"".join(sf.got).decode()
    reactor.stop()


reactor.callLater(3, finish)
reactor.run()
print(json.dumps(results))
