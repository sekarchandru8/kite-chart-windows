"""Desktop window: starts the Flask backend and opens the pywebview window."""

from __future__ import annotations

import os
import threading

from werkzeug import serving

from . import localpages, winapp
from .kite import log
from .store import CONFIG_PATH, _port
from .web import app, expect_page, keep_loading

# On Windows, "reuse address" lets two programs listen on the same port at once,
# each getting some of the requests. Off: a port in use fails, as it should.
serving.ThreadedWSGIServer.allow_reuse_address = False


# =============================================================================
# Desktop launcher
# =============================================================================
def start_server(port: int):
    """The Flask backend on 127.0.0.1:port, serving in a background thread.
    make_server opens the port before returning, so the window can load at
    once (and a port already in use fails here, with a clear error). It's
    what app.run() uses underneath, without its startup banner and
    "development server" warning in the log. threaded: the OAuth /callback
    and API calls are served concurrently."""
    server = serving.make_server("127.0.0.1", port, app, threaded=True)
    threading.Thread(target=server.serve_forever, name="kite-http", daemon=True).start()
    log.info("Kite Chart started: http://127.0.0.1:%d", port)
    return server


def main() -> None:
    if not winapp.webview2_version():
        winapp.message("Kite Chart needs Microsoft Edge WebView2, which isn't installed on this PC.\n\n"
                       f"Install the \"Evergreen Runtime\" from:\n{winapp.WEBVIEW2_URL}")
        return
    port = _port()
    try:
        start_server(port)
    except (OSError, SystemExit) as e:      # werkzeug turns "port in use" into SystemExit
        log.error("could not listen on port %d: %r", port, e)
        winapp.message(f"Kite Chart could not start: another program is using port {port}.\n\n"
                       f"Close that program and open Kite Chart again. (The port is set in {CONFIG_PATH}; "
                       "a different one also needs a new redirect URL in your Kite developer console.)")
        return

    import webview
    origin = f"http://127.0.0.1:{port}"
    localpages.install(origin)
    url = origin + "/"
    up = expect_page("main")
    win = webview.create_window(
        winapp.TITLE,
        url,
        width=1600,
        height=950,
        min_size=(1000, 680),
    )
    # KITE_DEBUG=1 enables right-click -> Inspect (DevTools) for frontend debugging.
    # private_mode keeps the WebView's cookies/cache/history in a temporary folder
    # that is deleted on exit, so the brokerage window (or any other) leaves
    # nothing on disk once closed.
    webview.start(lambda: keep_loading(win, url, up),
                  gui="edgechromium", debug=os.environ.get("KITE_DEBUG") == "1", private_mode=True)
