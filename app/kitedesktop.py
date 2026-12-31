"""Kite 2×2 Charts (desktop application).

Live 2×2 chart pages; every stock list comes from Zerodha Kite itself:

  * Top Gainers           (page 1)  biggest % rise vs previous close
  * Top Losers            (page 6)  biggest % fall vs previous close
  * Active Stock Gainers  (page 3)  most active (volume + value), top 4 gainers
  * Active Stock Losers   (page 4)  most active (volume + value), top 4 losers
  * Static (page 2)               your own symbols
  * Watchlist (page 5)            your saved stocks, one chart at a time

The lists are built from one Kite Connect quote sweep of the chosen universe
(every NSE equity in Kite's instrument list, or only F&O stocks from Kite's
NFO instruments).

The Python side lives in the kitechart/ package (this file only starts it):
  * kitechart/store.py      JSON config store (data/config.json)
  * kitechart/kite.py       KiteService (`service`), built from these parts:
      kite_client.py          app log, errors, FastKiteConnect
      kite_auth.py            login (User ID + password + 2FA), 8 h session
      kite_quotes.py          instruments, search, quotes, circuits, leverage
      kite_market.py          Kite's own market lists (ranked in Rust)
      kite_candles.py         historical candles (paced, cached in Rust)
  * kitechart/market_cap.py  company-size ranks, from NSE's daily file
  * kitechart/ticker.py     KiteTicker websocket -> browser (Server-Sent Events)
  * kitechart/web.py        Flask backend + routes, serving the HTML/CSS/JS
                            frontend (app/templates/, app/static/)
  * kitechart/floorplan.py  the Floorplan tab
  * kitechart/desktop.py    desktop launcher via pywebview
  * kitechart/localpages.py the pages reach the window without the network
  * kitechart/winapp.py     Windows: one copy at a time, log file, message boxes

Python + Rust: all pure data crunching runs in the Rust extension module
`kitecore` (./kitecore, built with PyO3/maturin): the raw Kite
quote sweep -> gainers / losers / most-active ranking (kitecore.Market), the
MIS-leverage filter, the instrument map and symbol search, candle conversion
+ week/month resampling, and the brokerage/P&L report. Python keeps the I/O:
Flask, Kite Connect, the KiteTicker websocket and the pywebview window.

Run:    double-click "Kite Chart.exe" (or, from source, python app/kitedesktop.py)
Build:  packaging/build.ps1
"""

import sys

from kitechart import winapp

# First of all: a second start only brings the open window forward, and the
# .exe (no console) writes what it logs to kitechart.log from the start.
if __name__ == "__main__":
    if not winapp.only_copy():
        if not winapp.show_running_copy():
            winapp.message("Kite Chart is already starting or closing. Try again in a moment.", error=False)
        sys.exit(0)
    if sys.stderr is None:
        winapp.open_log()

from kitechart import floorplan  # noqa: E402,F401  (registers the Floorplan routes)
from kitechart.desktop import main  # noqa: E402
from kitechart.kite import log  # noqa: E402
from kitechart.web import app  # noqa: E402,F401  (the Flask app, for tests and tools)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log.exception("Kite Chart stopped")
        winapp.message(f"Kite Chart stopped because of an error:\n\n{type(e).__name__}: {e}\n\n"
                       f"Details are in {winapp.log_path()}")
        sys.exit(1)
