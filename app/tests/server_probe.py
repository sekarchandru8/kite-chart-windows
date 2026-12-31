"""Helper for test_kitedesktop.ServerLogTests (its own process: the tests
block network connections, this needs a real one to 127.0.0.1).

Starts the backend exactly as the app does (desktop.start_server) on a
throw-away config, makes a few requests (one ok, one 404, one refused
login), and exits; everything the app would have written to
data/kitechart.log comes out on stderr."""

import os
import socket
import sys
import tempfile
import urllib.error
import urllib.request

sys.modules["keyring"] = None
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from kitechart import store                     # noqa: E402

tmp = tempfile.mkdtemp(prefix="kc-server-probe-")
store.CONFIG_PATH = os.path.join(tmp, "config.json")
store.DATA_DIR = tmp
import kitedesktop  # noqa: E402,F401  (all routes, as in the app)
from kitechart.desktop import start_server  # noqa: E402

s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()
server = start_server(port)
for path in ("/api/status", "/api/no-such-route", "/api/lists"):   # 200, 404, 401 (not logged in)
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10).read()
    except urllib.error.HTTPError as e:
        e.read()
server.shutdown()
print("done", flush=True)
