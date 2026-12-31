"""HTTPS / WSS certificate checks for every connection to Zerodha.

* One list of trusted root certificates, written to ca-bundle.pem in the data
  folder at each start: certifi's (Mozilla's) roots plus the ones Windows
  trusts for websites. Windows' own list alone isn't enough (it downloads
  roots only when a Windows program first needs them); certifi's alone fails
  on PCs whose antivirus or company network checks HTTPS with its own root.
* REST + login (requests) read it through REQUESTS_CA_BUNDLE.
* Live ticks (KiteTicker, Twisted): kiteconnect's own connect() uses Twisted's
  ClientContextFactory, which checks NO certificate: anyone able to intercept
  the connection (public Wi-Fi, a hostile router) could pose as ws.kite.trade
  and receive the access token in the websocket URL. tick_tls() checks the
  certificate chain against the same list and that it names the host.
"""

from __future__ import annotations

import functools
import os
import re
import ssl as _ssl

import certifi

from . import store

_SERVER_AUTH = "1.3.6.1.5.5.7.3.1"     # "may identify a website"
_PEM = re.compile(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.S)


def _windows_roots() -> list[bytes]:
    """The root certificates Windows trusts for websites, as PEM. One that
    OpenSSL can't read is left out (it would make the whole list unreadable)."""
    out = []
    for der, encoding, trust in _ssl.enum_certificates("ROOT"):
        if encoding != "x509_asn" or not (trust is True or _SERVER_AUTH in trust):
            continue
        try:
            _ssl.SSLContext(_ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=der)
        except _ssl.SSLError:
            continue
        out.append(_ssl.DER_cert_to_PEM_cert(der).encode())
    return out


def use_system_certificates() -> None:
    """Write the list and point requests at it (unless the user already chose a
    bundle with REQUESTS_CA_BUNDLE). Read on every request, so this only has to
    run before the first one. If it can't be written, certifi's own is used."""
    if os.environ.get("REQUESTS_CA_BUNDLE"):
        return
    path = os.path.join(store.DATA_DIR, "ca-bundle.pem")
    try:
        with open(certifi.where(), "rb") as f:
            store.write_private(path, b"\n".join([f.read(), *_windows_roots()]))
    except OSError:
        return
    os.environ["REQUESTS_CA_BUNDLE"] = path


@functools.cache
def _trust_root():
    from twisted.internet import ssl
    with open(os.environ.get("REQUESTS_CA_BUNDLE") or certifi.where(), "rb") as f:
        pems = dict.fromkeys(_PEM.findall(f.read()))       # each one once
    return ssl.trustRootFromCertificates([ssl.Certificate.loadPEM(p) for p in pems])


def tick_tls(host: str, trust_root=None):
    """TLS options for the tick websocket: the server must present a valid
    certificate for `host`, signed by a root in the list above (or by
    `trust_root`, which the tests use for their own local server)."""
    from twisted.internet import ssl
    return ssl.optionsForClientTLS(host, trustRoot=trust_root or _trust_root())
