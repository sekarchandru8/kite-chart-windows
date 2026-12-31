# Development (Windows version)

How Kite Chart for Windows is built and tested. To use it, see [README.md](README.md). It comes from the Linux version, [kite-chart-linux](https://github.com/sekarchandru8/kite-chart-linux): the lists, charts, indicators, login and charges are the same code.

## Folders

```text
app/kitedesktop.py       starts the app
app/kitechart/           the Python side: Flask, Kite Connect, live ticks, settings
  localpages.py            Windows: hands the pages to the window without the network
  winapp.py                Windows: one copy at a time, log file, message boxes, WebView2 check
  tls.py                   certificate checks (certifi's + Windows' root certificates)
app/templates, static/   the pages, their stylesheet, scripts and chart library
app/tests/               the tests
kitecore/                the Rust core (lists, candles, charges, ticks, RAM meter)
packaging/               build.ps1, the PyInstaller recipe, the icon
```

Settings, the log and the certificate list are in `%LOCALAPPDATA%\Kite Chart`. Set `KITE_DATA_DIR` to use another folder.

## Build

Needs Python 3.13, Rust 1.85 or newer ([rustup.rs](https://rustup.rs)) and the Visual Studio C++ build tools.

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This makes the folder `Kite Chart` beside the source folder (`-Out FOLDER` for another place), replacing the previous build. Close the app first. With [Inno Setup](https://jrsoftware.org/isinfo.php) installed it also makes the installer, `Kite-Chart-Setup.exe` (`packaging/setup.iss`); the version number is at the top of `build.ps1`. Working files go to `%LOCALAPPDATA%\KiteChartBuild`, which is safe to delete.

## Run from source and test

```powershell
$py = "$env:LOCALAPPDATA\KiteChartBuild\venv\Scripts\python.exe"
& $py app\kitedesktop.py                                   # KITE_DEBUG=1: right-click -> Inspect
& $py -m unittest discover -s app\tests                    # Python + JavaScript (needs Node.js)
& $py app\tests\live_check.py                              # against the real Zerodha; log in in the app first
```

Rust tests need the Python DLL and its standard library:

```powershell
$base = & $py -c "import sys; print(sys.base_prefix)"
$env:PATH = "$base;$env:PATH"; $env:PYTHONHOME = $base; $env:PYO3_PYTHON = $py
$env:CARGO_TARGET_DIR = "$env:LOCALAPPDATA\KiteChartBuild\target"
cargo test --manifest-path kitecore\Cargo.toml
```

## Why the pages don't go over HTTP

Programs that look inside web traffic (antivirus, ad blockers) also look at connections to 127.0.0.1. On the first PC this was built on, something cut off most loads of the main page ("The connection was reset"); a plain Python web server had the same trouble there. So `localpages.py` answers the windows' GET requests inside the process, through WebView2's WebResourceRequested. The live stream, POST requests and the website login still use HTTP. As a safety net, a window whose page hasn't started after a few seconds is loaded again (`keep_loading` in `web.py`), and dropped reads are retried (`fetchRead` in `core.js`).

## Zerodha's charges

The rates are in `kitecore/src/brokerage.rs`, with `RATES_CHECKED`, the day they were last compared with zerodha.com/charges. Once that is over 6 months old, the Brokerage window and the Floorplan say so. Then compare them, change any that differ (and the figures in that file's tests), set the date, run the Rust tests and build again.
