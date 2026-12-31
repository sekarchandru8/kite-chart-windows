"""The app's own pages, handed to its windows inside the process.

Antivirus programs and ad blockers that look inside web traffic also look at
connections to 127.0.0.1. On the PC this was first built on, one of them cut
off nearly every load of the app's main page. The windows therefore don't ask
for the pages, scripts and data over the network: WebView2 offers each request
to the app first (WebResourceRequested), and what Flask answers goes straight
back. Same routes, same address, same checks; only the way there is shorter.

Still over HTTP on 127.0.0.1: the live stream (it never ends, and a reply here
must be complete), everything sent to the app (POST), and the login through
Zerodha's website, which arrives as a redirect."""

from __future__ import annotations

import base64
import threading
from http import HTTPStatus
from urllib.parse import urlsplit

from werkzeug.test import Client

from .kite import log, warn_throttled
from .web import app

_OVER_HTTP = ("/api/stream", "/login/browser", "/callback")


def answers(method: str, uri: str, origin: str) -> bool:
    """Is this request one to answer here? `origin`: http://127.0.0.1:<port>."""
    u = urlsplit(uri)
    return method == "GET" and f"{u.scheme}://{u.netloc}" == origin and u.path not in _OVER_HTTP


def reply(uri: str, origin: str) -> tuple[bytes, int, str]:
    """What the app answers to GET `uri`: body, status, headers (one per line)."""
    u = urlsplit(uri)
    r = Client(app).get(u.path or "/", query_string=u.query, base_url=origin)
    try:
        return r.get_data(), r.status_code, "\r\n".join(f"{k}: {v}" for k, v in r.headers.items())
    finally:
        r.close()


def install(origin: str) -> None:
    """Make every window opened from now on ask here first."""
    from webview.platforms.edgechromium import EdgeChrome   # first: it starts .NET (pythonnet)
    from System import Action, Convert
    from System.IO import MemoryStream

    passed_on = EdgeChrome.on_web_resource_request

    def on_request(self, sender, args):
        uri = str(args.Request.Uri)
        if not answers(str(args.Request.Method), uri, origin):
            return passed_on(self, sender, args)
        deferral = args.GetDeferral()                       # the page waits, the window doesn't freeze

        def respond(body: bytes, status: int, headers: str) -> None:
            try:
                stream = MemoryStream(Convert.FromBase64String(base64.b64encode(body).decode()))
                args.Response = sender.Environment.CreateWebResourceResponse(
                    stream, status, HTTPStatus(status).phrase, headers)
            except Exception as e:                          # not answered: WebView2 asks over HTTP
                warn_throttled("page:respond", f"could not answer {uri} directly: {e!r}")
            finally:
                deferral.Complete()

        def work() -> None:
            try:
                got = reply(uri, origin)
            except Exception as e:
                log.exception("answering %s", uri)
                got = (f"Internal error: {e}".encode(), 500, "Content-Type: text/plain")
            try:                                            # WebView2 may only be touched on its own thread
                self.webview.BeginInvoke(Action(lambda: respond(*got)))
            except Exception:
                pass                                        # the window was closed meanwhile

        threading.Thread(target=work, name="page-reply", daemon=True).start()
        return None

    EdgeChrome.on_web_resource_request = on_request
