# Kite 2×2 Charts

A Windows desktop app that shows live 2×2 pages of stock charts from **Zerodha Kite**: top gainers, top losers, most active stocks and your own picks, with indicators and ready-worked intraday quantities. Built with Python and Rust.

![Kite 2×2 Charts: the Top Gainers page with four live charts](docs/images/top-gainers.png)

*The pictures were taken in the Linux version, which has the same pages. The Amount, filters and watchlist are examples, and the trades in the Brokerage picture are made up. The stocks are simply what the lists held that day, not recommendations.*

**Contents:** [What you need](#what-you-need) · [Install](#install) · [Connect it to Zerodha](#connect-it-to-zerodha) · [Using the app](#using-the-app) · [Updating](#updating) · [Moving to another PC](#moving-to-another-pc) · [Your login details](#your-login-details) · [Troubleshooting](#troubleshooting)

> [!IMPORTANT]
> **A paid Kite Connect API subscription from Zerodha (₹500 per month) is required.** The app doesn't work without it.

> [!NOTE]
> Unofficial: this app is not made, endorsed or supported by Zerodha. "Zerodha" and "Kite" are Zerodha's names. The app places no orders and is not financial advice. Check prices, quantities and charges in Kite before you trade.

## Features

- **Four live charts per page**, updated tick by tick over Kite's websocket
- **Top Gainers and Top Losers**, plus the biggest movers among the **most active** stocks
- **All NSE equities or only F&O stocks**, filtered by price, volume and MIS leverage
- **Indicators:** SMA, VWAP with bands, volume, volume profile, fair value gaps and order blocks
- **Timeframes** from 1 minute to 1 month
- **Quantity on every chart:** what your amount buys with the stock's MIS leverage
- **Company-size rank after every symbol**, by market cap among NSE's EQ stocks
- **Watchlist**, your own symbols, and tabs that open in separate windows
- **Zerodha Brokerage window:** today's P&L after all charges
- **Login secrets in Windows Credential Manager**, not in a plain file

## What you need

- **64-bit Windows 10 or 11** and an internet connection. (Microsoft Edge WebView2 draws the window; Windows 11 has it, and the app says so if it is missing.)
- A Zerodha account
- The **Connect** plan of [Kite Connect](https://developers.kite.trade): ₹500 per month (price checked December 2026). The free Personal plan has no live prices or past candles.

## Install

**[⬇ Download Kite-Chart-Setup.exe](https://github.com/sekarchandru8/kite-chart-windows/releases/latest/download/Kite-Chart-Setup.exe)** (about 19 MB, 64-bit Windows 10 version 1809 or newer, or Windows 11)

You don't need Python, Rust or administrator rights. Setup contains the app and all its libraries.

### Step by step

1. **Download** `Kite-Chart-Setup.exe` with the link above. If the browser says the file isn't commonly downloaded, choose **Keep**.
2. **Double-click** the downloaded file. If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**. It appears because the installer isn't signed.
3. **Choose** whether you want a Desktop shortcut and click **Next**, then **Install**.
4. **Wait** for it to finish. If Microsoft Edge WebView2, which draws the window, is missing, setup downloads it from Microsoft and installs it. That needs an internet connection.
5. **Click Finish** with **Open Kite Chart** ticked. Later, open it from the Start menu or the Desktop shortcut.
6. **Connect your Zerodha account:** the top bar says **no keys** at first. Follow [Connect it to Zerodha](#connect-it-to-zerodha) below. You do that once; after that you only log in each day.

To check that all is well, open the **Floorplan** tab after logging in: everything should be green.

### Where things are

| What | Where |
|---|---|
| The app | `%LOCALAPPDATA%\Programs\Kite Chart` |
| Your settings and the log | `%LOCALAPPDATA%\Kite Chart` |
| Your login secrets | Windows Credential Manager |

### Check the download (optional)

The [release page](https://github.com/sekarchandru8/kite-chart-windows/releases/latest) lists the installer's SHA-256. Compare it with yours, in PowerShell:

```powershell
Get-FileHash "$env:USERPROFILE\Downloads\Kite-Chart-Setup.exe"
```

### If setup doesn't work

| Problem | What to do |
|---|---|
| Setup says Kite Chart is running | Close all its windows, then click **OK** or **Retry**. |
| "Microsoft Edge WebView2 could not be downloaded" | Check the internet connection and run setup again, or install the [Evergreen Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) yourself first. |
| The antivirus blocks the file | Check the download as above, then allow it in the antivirus. |
| The app is installed but something is wrong | See [Troubleshooting](#troubleshooting). |

### Uninstall

Open **Settings > Apps > Installed apps** (Windows 10: **Apps & features**), find **Kite Chart** and choose **Uninstall**. Your settings and login stay on the PC. To remove them too, delete the folder `%LOCALAPPDATA%\Kite Chart` and the "Kite Chart" entries in Control Panel > Credential Manager > Windows Credentials.

To build the app from this source instead, see [DEVELOPMENT.md](DEVELOPMENT.md).
## Connect it to Zerodha

You do steps 1 to 3 only once.

**1. Create your Kite Connect app.** Sign up at [developers.kite.trade](https://developers.kite.trade) and create an app on the **Connect** plan. Enter your Zerodha User ID and exactly this redirect URL:

```
http://127.0.0.1:5000/callback
```

Zerodha then shows you an **API key** and an **API secret**.

**2. Open Kite Chart.** Until your keys are saved, the top bar says **no keys**. Click **API keys**.

![The top bar before setup: "no keys", with the API keys button beside it](docs/images/bar-no-keys.png)

**3. Enter your details and click Save.** Fill in the API key, the API secret, your Zerodha User ID and your Zerodha password. Leave **Passphrase for a new PC** empty unless you are [moving to another PC](#moving-to-another-pc).

![The API keys window](docs/images/api-keys.png)

**4. Log in.** The status is now **logged out**. Click **Login**.

![The top bar when logged out](docs/images/bar-logged-out.png)

**5. Type your code and click Log in.** The window says which code Zerodha wants: the app code from the Kite mobile app, or the 6-digit code from your authenticator app.

![The login window, asking for the 2FA or app code](docs/images/login.png)

**6. You are connected.** The status changes to **live**, with the time left in this login beside it, and the charts fill in.

![The top bar when logged in: "live" and the time left](docs/images/bar-live.png)

A login lasts 8 hours, or until 06:00 IST, when Zerodha ends every login. Next time you only need steps 4 and 5.

If the **Login** button doesn't work, open **API keys** and use **Log in on Zerodha's website** instead.

## Using the app

### Your first few minutes

1. Click **Login** and type your code. The status beside it changes to **live**.
2. Type the money you want to use in **Amount ₹**. Every chart then shows a **Qty**.
3. Open **Top Gainers**. The four charts fill by themselves and follow the market.
4. Choose a timeframe for all charts in **Default TF**, or for one chart in its own menu.
5. Click **Filters ▾** to set the price range, volume and leverage you want.
6. To follow a stock of your own, add it in **Watchlist**, or search for it in **Static**.

### Reading a chart

![One chart, with its stock, leverage, quantity, open price and percentage lines](docs/images/chart.png)

| On the chart | What it means |
|---|---|
| **APOLLOPIPE** | The stock's symbol. Double-click it to copy it. |
| **-1181/2470** (right after the symbol, as in APOLLOPIPE-1181/2470) | The company's size: its rank by market value (market cap) among NSE's normally traded (EQ) companies, 1 being the biggest. Updated from NSE's daily file. Blank for anything else, such as an ETF, an SME stock or a delivery-only (BE/BZ) stock. It is never copied with the symbol. |
| **4.04x** | The stock's intraday (MIS) leverage |
| **5m** | This chart's timeframe, from 1 minute to 1 month |
| **Qty 94** | How many shares your amount buys or shorts intraday: amount × leverage ÷ price, minus the Threshold. It uses Kite's latest price, which after the market closes can differ slightly from the last candle. |
| **⏱ closed** | The market is closed. While it is open, this counts down to the end of the current candle. |
| **Vol 2.05M -2.89%** | Volume so far today, and the change from the previous close |
| **OPEN** | Today's opening price (yellow dashed line). Before today's is set (about 09:08) and on holidays, the last session's. |
| **+10% / -10% / +20% / -20%** | That far above or below the opening price (thin red lines, when in view), with the price on the right axis |
| **Lower circuit / Upper circuit: no price move since …** | The price has been stuck at that limit for 15 minutes or more. A stock stuck at any other price says **No price move since …** |
| **● frozen** | You scrolled this chart back until its newest candle went off screen, so it stopped following the live price. Click **⟳**, or scroll forward again, to return to live. Zooming with the newest candle in view keeps the chart live, and a live chart re-fits its price axis by itself if the price runs off the top or bottom. |

Click **▾** beside the volume at the top left to list every indicator's value. Here the chart has also been scrolled back, so it says **● frozen**:

![A scrolled-back chart: "frozen", with the list of indicator values open](docs/images/chart-frozen.png)

The buttons along the top of each chart:

| Button | What it does |
|---|---|
| **SMA** | Moving averages of 10, 20, 50, 100 and 200 candles |
| **VOL** | Volume bars |
| **VP** | Volume profile: how much was traded at each price |
| **VWAP** | Volume-weighted average price, with its upper (UB) and lower (LB) bands |
| **FVG** | Fair value gaps |
| **OB** | Order blocks |
| **⊞** | Opens the stock in its own tab, with 1m, 5m, 15m and 1D charts |
| **＋ / －** | Zooms in or out |
| **⟳** | Refreshes the chart and returns to the live candle |

#### What each indicator looks like

| | |
|---|---|
| **SMA**: five moving averages<br>![SMA](docs/images/ind-sma.png) | **VOL**: volume of each candle<br>![Volume](docs/images/ind-vol.png) |
| **VP**: volume at each price; the yellow line is the most traded price<br>![Volume profile](docs/images/ind-vp.png) | **VWAP**: the average price, with a band above and below<br>![VWAP](docs/images/ind-vwap.png) |
| **FVG**: green gaps are bullish, red gaps bearish<br>![Fair value gaps](docs/images/ind-fvg.png) | **OB**: blue blocks are bullish, orange blocks bearish<br>![Order blocks](docs/images/ind-ob.png) |

### Tabs

| Tab | What it shows |
|---|---|
| **Floorplan** | A map of the app's connections: green works, red is broken |
| **Top Gainers** | The 4 biggest % gainers against the previous close |
| **Top Losers** | The 4 biggest % losers against the previous close |
| **Active Stock Gainers** | The 4 biggest % gainers among the most active stocks |
| **Active Stock Losers** | The 4 biggest % losers among the most active stocks |
| **Static** | Up to 4 symbols of your own. Search for one, choose Chart 1 to 4, then click **Search**. |
| **Watchlist** | Your saved stocks, one chart at a time |

Click **⧉** on a tab to open it in its own window.

**Top Losers**

![The Top Losers page](docs/images/top-losers.png)

**Active Stock Gainers**

![The Active Stock Gainers page](docs/images/active-gainers.png)

**Active Stock Losers**

![The Active Stock Losers page](docs/images/active-losers.png)

**Static**: type part of a symbol or company name and pick it from the list. It goes into the chart chosen beside the box.

![The Static page, searching for a symbol](docs/images/static.png)

**One stock, four timeframes**: click **⊞** on any chart to open that stock in its own tab with 1m, 5m, 15m and 1D charts. Click **✕** on the tab to close it. In a page opened in its own window, **⊞** opens the stock in another new window.

![A stock in its own tab with four timeframes](docs/images/stock-tab.png)

**Floorplan**: checks every part of the app and its connection to Zerodha. Click **↻ Re-check** to run the checks again. Look here first if something doesn't work.

![The Floorplan page with every connection working](docs/images/floorplan.png)

**Tabs ▾** hides or shows tabs:

![The Tabs menu](docs/images/menu-tabs.png)

Before 09:15 and on holidays, the lists show the last trading session.

### Filters

![The top bar with Filters open](docs/images/filters.png)

The top bar normally shows only Zerodha Brokerage, **⟳ Refresh page** (reloads every chart on the page), the RAM meter, Default TF, **API keys** (your Zerodha details, and the passphrase for a new PC), Login / Logout and Amount ₹. Click **Filters ▾** for the rest:

| Setting | What it does |
|---|---|
| **Universe** | Ranks all NSE equities, or only F&O stocks |
| **Top 100** | Ticked: the 100 biggest companies (rank 1–100 after the symbol) can appear in the lists. Unticked: they are left out, and the remaining stocks take their places. The Static and Watchlist tabs always show what you picked |
| **Min ₹ / Max ₹** | Only lists stocks in this price range |
| **Min Vol** | The lowest day volume for Top Gainers and Top Losers |
| **Refresh** | How often the lists are updated, in seconds |
| **auto** | Applies a change at once. Without it, click **Apply**. |
| **Leverage** | Only shows stocks with at least (≥) or at most (≤) this MIS leverage |
| **Threshold** | Shares taken off every Qty, as a safety margin |

The filters are hidden each time the app starts, but **their saved values still apply**. A stock without MIS leverage is always skipped in the four lists.

### Watchlist

![The Watchlist page: one large chart and the saved stocks](docs/images/watchlist.png)

Type a symbol in **Add symbol** to save it. Click a stock in the list to chart it, or **✕** to remove it. Last price, change and volume keep updating.

### Zerodha Brokerage

This button opens a window with today's profit or loss after Zerodha's charges, worked out from your trades of the day. Hold the mouse over a charge to see what it is made of. (These trades are made up.)

![The Zerodha Brokerage window with example trades](docs/images/brokerage.png)

## Updating

The app doesn't update itself. Close it, then download and run the newest [Kite-Chart-Setup.exe](https://github.com/sekarchandru8/kite-chart-windows/releases/latest): it replaces the old version. Your settings and login stay as they are.

## Moving to another PC

1. On the old PC, open **API keys**, choose a **Passphrase for a new PC** (at least 8 characters) and click **Save**. Close the app.
2. Install Kite Chart on the new PC, but don't open it yet. Then copy the settings folder: type `%LOCALAPPDATA%` in the File Explorer address bar, and copy `Kite Chart` from there to the same place on the new PC.
3. Open **Kite Chart.exe** there and type the passphrase when asked.

   ![The window that asks for the passphrase on the new PC](docs/images/restore.png)

## Your login details

- The API secret, Zerodha password and access token are kept in **Windows Credential Manager** (Control Panel > Credential Manager > Windows Credentials, under "Kite Chart").
- The API key, User ID and your settings are in `%LOCALAPPDATA%\Kite Chart\config.json`, in your own Windows user's folder and outside OneDrive.
- If Credential Manager can't be used, the secrets stay in that `config.json`, and the log says so.
- The copy for a new PC is encrypted with your passphrase, which isn't saved anywhere.
- Every connection to Zerodha checks its certificate.
- The company-size ranks come from NSE's public website. Nothing about you or your stocks is sent there.
- **Never publish or share** the `%LOCALAPPDATA%\Kite Chart` folder.

## Troubleshooting

| Problem | What to do |
|---|---|
| A second start only shows the open window | That is intended: one copy runs at a time. |
| "Another program is using port 5000" | Close that program. The login address you gave Zerodha uses this port. |
| "Kite Chart needs Microsoft Edge WebView2" | Install the Evergreen Runtime from the address in the message. |
| The status says **no keys** | Click **API keys** and save your details. See [Connect it to Zerodha](#connect-it-to-zerodha). |
| The app code doesn't arrive, or Login fails | Check the User ID and password in **API keys**, or use **Log in on Zerodha's website** there. |
| The lists are empty | Log in first, then check the values under **Filters ▾**. |
| Live prices stop, or a window stays empty | An antivirus or ad blocker may be interfering with local traffic: exclude **Kite Chart.exe** or `127.0.0.1` in it. |
| Something else | Look at the **Floorplan** tab and `%LOCALAPPDATA%\Kite Chart\kitechart.log`. |

## For developers

[DEVELOPMENT.md](DEVELOPMENT.md) covers how the app is built, the files and the tests.

## Licence

[MIT](LICENSE): free to use, change and share, with no warranty. The chart library is TradingView's [lightweight-charts](https://github.com/tradingview/lightweight-charts), under Apache-2.0.
