"""Live ticks: KiteTicker websocket -> the browser via Server-Sent Events."""

from __future__ import annotations

import queue
import threading
from urllib.parse import urlparse

from autobahn.twisted.websocket import connectWS
from kiteconnect import KiteTicker
from twisted.internet import reactor

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from .store import json_bytes, load
from .kite import KiteError, KiteService, service, warn_throttled
from .tls import tick_tls


# =============================================================================
# Live tick streaming  (KiteTicker websocket -> browser via Server-Sent Events)
# =============================================================================
# Replaces the old 3s /api/ltp polling: Kite pushes ticks over a websocket, we
# fan them out to the browser through SSE so the forming candle tracks price in
# real time (like TradingView) instead of lurching once every few seconds.
# Quote mode (not LTP) so each tick also carries the day's cumulative volume,
# which the browser turns into the forming candle's volume.
class FastKiteTicker(KiteTicker):
    """KiteTicker whose binary frames are decoded in Rust. Frames with
    timestamped packets (full mode) fall back to kiteconnect's decoder."""

    def _parse_binary(self, bin):
        ticks = kitecore.parse_ticks(bin)
        return ticks if ticks is not None else super()._parse_binary(bin)

    def connect(self, threaded=False, disable_ssl_verification=False, proxy=None):
        """kiteconnect's connect(), except that the wss:// connection checks
        ws.kite.trade's certificate (kiteconnect's checks none: see tls.py).
        disable_ssl_verification is ignored on purpose. Reconnects reuse the
        same checked connection."""
        self._create_connection(self.socket_url, useragent=self._user_agent(),
                                proxy=proxy, headers={"X-Kite-Version": "3"})
        tls = tick_tls(urlparse(self.socket_url).hostname or "") if self.factory.isSecure else None
        connectWS(self.factory, contextFactory=tls, timeout=self.connect_timeout)
        _start_reactor(threaded)


_reactor_lock = threading.Lock()
_reactor_started = False


def _start_reactor(threaded: bool) -> None:
    """Run Twisted's reactor once (in a daemon thread when `threaded`), as
    kiteconnect's connect() does; later connects reuse it. The flag (not
    reactor.running, which turns true only once the thread is going) keeps two
    quick connects from starting it twice."""
    global _reactor_started
    with _reactor_lock:
        if _reactor_started or reactor.running:
            return
        _reactor_started = True
    if threaded:   # signals can only be installed on the main thread
        # (type: ignore: Twisted swaps its reactor in at run time, so the type
        # checker sees a stand-in; this is how Twisted's own docs start it.)
        threading.Thread(target=reactor.run, kwargs={"installSignalHandlers": False},  # type: ignore[misc]
                         name="kite-ticker", daemon=True).start()
    else:
        reactor.run()  # type: ignore[misc]


def _sse_ticks(ticks: list[dict]) -> bytes:
    """One Server-Sent Events message carrying a batch of live ticks."""
    return b"data: " + json_bytes({"ticks": ticks}) + b"\n\n"


class TickerHub:
    def __init__(self, svc: KiteService):
        self._svc = svc
        self._lock = threading.Lock()
        self._kws: KiteTicker | None = None
        self._token_used = ""              # access_token the live socket was opened with
        self._tokens: set[int] = set()     # instrument tokens currently subscribed
        self._tok2sym: dict[int, str] = {} # token -> "SYMBOL" for tick fan-out
        self._prices: dict[int, float] = {}
        self._volumes: dict[int, int] = {}  # token -> cumulative day volume (quote mode)
        self._clients: set[queue.Queue] = set()   # one queue per SSE listener
        self._wants: dict[str, list[str]] = {}    # window id -> symbols it has on screen

    # ---- SSE client registry --------------------------------------------
    def add_client(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=100)
        with self._lock:
            self._clients.add(q)
            # Prime the fresh listener with the latest known prices so it isn't blank.
            snapshot = [{"symbol": self._tok2sym[t], "price": p, "volume": self._volumes.get(t)}
                        for t, p in self._prices.items() if t in self._tok2sym]
        if snapshot:
            try: q.put_nowait(_sse_ticks(snapshot))
            except queue.Full: pass
        return q

    def remove_client(self, q: queue.Queue) -> None:
        with self._lock:
            self._clients.discard(q)

    def health(self) -> dict:
        """Live state for the Floorplan tab."""
        with self._lock:
            kws = self._kws
            return {"connected": bool(kws is not None and kws.is_connected()),
                    "instruments": len(self._tokens), "listeners": len(self._clients)}

    def _fanout(self, ticks: list[dict]) -> None:
        with self._lock:
            clients = list(self._clients)
        msg = _sse_ticks(ticks)           # encoded once, however many windows listen
        for q in clients:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass   # slow listener: drop this batch, the next one carries the latest

    # ---- subscription management ----------------------------------------
    def set_symbols(self, symbols: list[str], client: str = "main") -> None:
        """Record which symbols one window (main or a popout) has on screen and
        stream the union across every open window."""
        with self._lock:
            self._wants[client] = list(symbols)
            union = sorted({s for syms in self._wants.values() for s in syms})
        self._apply_symbols(union)

    def drop_client(self, client: str) -> None:
        """A window closed: stop streaming symbols only it was showing."""
        with self._lock:
            if self._wants.pop(client, None) is None:
                return
            union = sorted({s for syms in self._wants.values() for s in syms})
        self._apply_symbols(union)

    def _apply_symbols(self, symbols: list[str]) -> None:
        """Point the live socket at exactly this set of symbols (subscribe the
        newcomers, drop the ones no longer on screen)."""
        cfg = load()
        k = cfg["kite"]
        if not (k["api_key"] and k["access_token"]):
            return
        want: dict[int, str] = {}
        for s in symbols:
            sym = s.split(":", 1)[1] if s.startswith("NSE:") else s
            if not sym:
                continue
            try:
                want[self._svc.token_for(sym)] = sym
            except KiteError:
                continue   # unknown ticker — skip, don't break the rest
        self._ensure_socket(k["api_key"], k["access_token"])
        with self._lock:
            self._tok2sym = dict(want)
            new_tokens = set(want)
            add = new_tokens - self._tokens
            drop = self._tokens - new_tokens
            self._tokens = new_tokens
            # Forget prices for tokens we no longer track.
            for t in drop:
                self._prices.pop(t, None)
                self._volumes.pop(t, None)
            kws = self._kws
        if kws is not None and kws.is_connected():
            if drop:
                try: kws.unsubscribe(list(drop))
                except Exception as e:
                    warn_throttled("ticks:unsubscribe", f"live ticks: unsubscribe failed: {e!r}")
            if add:
                try:
                    kws.subscribe(list(add))
                    kws.set_mode(kws.MODE_QUOTE, list(add))
                except Exception as e:
                    warn_throttled("ticks:subscribe", f"live ticks: subscribe failed ({len(add)} symbols): {e!r}")
        # If not connected yet, on_connect will subscribe the full set for us.

    def _ensure_socket(self, api_key: str, access_token: str) -> None:
        """Open the websocket lazily, and reopen it if the access token changed
        (e.g. after a re-login). The twisted reactor is started once, in a daemon
        thread, and reused for every reconnect."""
        with self._lock:
            if self._kws is not None and self._token_used == access_token:
                return
            old = self._kws
            self._kws = None
        if old is not None:
            try: old.close()
            except Exception as e:
                warn_throttled("ticks:close", f"live ticks: closing the old websocket failed: {e!r}")
        kws = FastKiteTicker(api_key, access_token)
        kws.on_connect = self._on_connect
        kws.on_ticks = self._on_ticks
        kws.on_close = self._on_close
        kws.on_error = self._on_error
        with self._lock:
            self._kws = kws
            self._token_used = access_token
        try:
            kws.connect(threaded=True)
        except Exception as e:
            warn_throttled("ticks:connect", f"live ticks: websocket connect failed: {e!r}")
            with self._lock:
                self._kws = None
                self._token_used = ""

    # ---- KiteTicker callbacks (run on the ticker's own reactor thread) ---
    def _on_connect(self, ws, _response):
        with self._lock:
            toks = list(self._tokens)
        if toks:
            try:
                ws.subscribe(toks)
                ws.set_mode(ws.MODE_QUOTE, toks)
            except Exception as e:
                warn_throttled("ticks:resubscribe", f"live ticks: re-subscribe after connect failed: {e!r}")

    def _on_ticks(self, ws, ticks):
        out = []
        with self._lock:
            for t in ticks:
                tok = t.get("instrument_token")
                price = t.get("last_price")
                if tok is None or price is None:
                    continue
                self._prices[tok] = price
                vol = t.get("volume_traded")
                if vol is not None:
                    self._volumes[tok] = vol
                sym = self._tok2sym.get(tok)
                if sym:
                    out.append({"symbol": sym, "price": price, "volume": vol})
        if out:
            self._fanout(out)

    def _on_close(self, ws, code, reason):
        # KiteTicker auto-reconnects; on_connect re-subscribes.
        warn_throttled("ticks:closed", f"live ticks: websocket closed ({code} {reason}); reconnecting")

    def _on_error(self, ws, code, reason):
        warn_throttled("ticks:error", f"live ticks: websocket error ({code} {reason})")


ticker_hub = TickerHub(service)


