//! Kite's own market lists: top gainers, top losers and most-active stocks,
//! built only from Zerodha Kite Connect data (no NSE website).
//!
//! Python sweeps the chosen universe with Kite's /quote API (500 instruments
//! per call) and hands the raw reply bodies to `Market`, which parses them
//! here without the GIL and keeps the rows in Rust. The chart pages then ask
//! `Market` for their ranked lists:
//!
//!   * movers()       top gainers / top losers by % change vs previous close
//!   * most_active()  the highest-volume and highest-traded-value stocks,
//!                    split into their biggest gainers and losers
//!   * breadth()      advances / declines / unchanged for the status bar
//!
//! `fno_underlyings` turns Kite's NFO instrument dump into the F&O stock list
//! (the "F&O stocks" universe, like Kite's own screener offers).

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use serde::Deserialize;
use std::cmp::Ordering;
use std::collections::{BTreeSet, HashMap, HashSet};

use crate::pyfloat::py_round;

#[derive(Deserialize, Default)]
struct Ohlc {
    open: Option<f64>,
    high: Option<f64>,
    low: Option<f64>,
    close: Option<f64>,
}

#[derive(Deserialize)]
struct Quote {
    last_price: Option<f64>,
    volume: Option<f64>,
    average_price: Option<f64>,
    ohlc: Option<Ohlc>,
    last_trade_time: Option<String>,
    upper_circuit_limit: Option<f64>,
    lower_circuit_limit: Option<f64>,
}

#[derive(Deserialize)]
struct QuoteResp {
    status: Option<String>,
    data: Option<HashMap<String, Quote>>,
}

#[derive(Clone)]
struct Row {
    symbol: String,
    ltp: f64,
    volume: f64,
    value: f64,
    pct: f64,
    change: f64,
    open: f64,
    high: f64,
    low: f64,
    prev_close: f64,
    upper: Option<f64>,
    lower: Option<f64>,
    day: String,
}

/// One raw Kite /quote reply -> rows (stocks that traded and have a previous close).
fn parse_quote_body(body: &[u8]) -> Result<Vec<Row>, String> {
    let resp: QuoteResp = serde_json::from_slice(body).map_err(|e| format!("quote reply: {e}"))?;
    if resp.status.as_deref() == Some("error") {
        return Err("quote reply: status error".into());
    }
    let mut out = Vec::new();
    for (key, q) in resp.data.unwrap_or_default() {
        let ltp = q.last_price.unwrap_or(0.0);
        let vol = q.volume.unwrap_or(0.0);
        let ohlc = q.ohlc.unwrap_or_default();
        let close = ohlc.close.unwrap_or(0.0);
        if ltp <= 0.0 || vol <= 0.0 || close <= 0.0 {
            continue;
        }
        let symbol = key.split_once(':').map(|(_, s)| s).unwrap_or(&key).to_string();
        let avg = q.average_price.filter(|a| *a > 0.0).unwrap_or(ltp);
        let day: String = q.last_trade_time.as_deref().unwrap_or("").chars().take(10).collect();
        out.push(Row {
            symbol,
            ltp,
            volume: vol,
            value: vol * avg,
            pct: py_round((ltp - close) / close * 100.0, 2),
            change: py_round(ltp - close, 2),
            open: ohlc.open.unwrap_or(0.0),
            high: ohlc.high.unwrap_or(0.0),
            low: ohlc.low.unwrap_or(0.0),
            prev_close: close,
            upper: q.upper_circuit_limit.filter(|v| *v > 0.0),
            lower: q.lower_circuit_limit.filter(|v| *v > 0.0),
            day,
        });
    }
    Ok(out)
}

fn in_range(ltp: f64, min_price: Option<f64>, max_price: Option<f64>) -> bool {
    !(min_price.is_some_and(|m| ltp < m) || max_price.is_some_and(|m| ltp > m))
}

/// Bigger first on `f`, ties: higher volume, then symbol (stable, deterministic).
fn desc_by(f: impl Fn(&Row) -> f64) -> impl Fn(&&Row, &&Row) -> Ordering {
    move |a, b| {
        f(b).partial_cmp(&f(a))
            .unwrap_or(Ordering::Equal)
            .then(b.volume.partial_cmp(&a.volume).unwrap_or(Ordering::Equal))
            .then(a.symbol.cmp(&b.symbol))
    }
}

fn row_dict<'py>(py: Python<'py>, r: &Row) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("symbol", &r.symbol)?;
    d.set_item("name", "")?;
    d.set_item("ltp", r.ltp)?;
    d.set_item("volume", r.volume)?;
    d.set_item("value", r.value)?;
    d.set_item("pct_change", r.pct)?;
    d.set_item("change", r.change)?;
    d.set_item("open", r.open)?;
    d.set_item("high", r.high)?;
    d.set_item("low", r.low)?;
    d.set_item("prev_close", r.prev_close)?;
    d.set_item("upper_circuit", r.upper)?;
    d.set_item("lower_circuit", r.lower)?;
    Ok(d)
}

fn list<'py>(py: Python<'py>, rows: &[&Row]) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for r in rows {
        out.append(row_dict(py, r)?)?;
    }
    Ok(out)
}

/// Split already-filtered rows into the `limit` biggest gainers and losers.
fn up_down<'py>(py: Python<'py>, rows: &[&Row], limit: usize) -> PyResult<Bound<'py, PyDict>> {
    let mut up: Vec<&Row> = rows.iter().copied().filter(|r| r.pct > 0.0).collect();
    up.sort_by(desc_by(|r| r.pct));
    up.truncate(limit);
    let mut down: Vec<&Row> = rows.iter().copied().filter(|r| r.pct < 0.0).collect();
    down.sort_by(desc_by(|r| -r.pct));
    down.truncate(limit);
    let out = PyDict::new(py);
    out.set_item("up", list(py, &up)?)?;
    out.set_item("down", list(py, &down)?)?;
    Ok(out)
}

/// A full Kite quote sweep of one universe, held in Rust.
#[pyclass(frozen)]
pub struct Market {
    rows: Vec<Row>,
    session: String,
}

#[pymethods]
impl Market {
    /// `bodies`: the raw /quote reply bodies of one sweep. Rows whose last
    /// trade isn't from the newest session seen are dropped (their volume is
    /// not today's: the stock didn't trade in this session).
    #[new]
    #[pyo3(signature = (bodies=Vec::new()))]
    fn py_new(py: Python<'_>, bodies: Vec<Bound<'_, PyBytes>>) -> PyResult<Self> {
        let slices: Vec<&[u8]> = bodies.iter().map(|b| b.as_bytes()).collect();
        py.detach(move || -> Result<Market, String> {
            let mut rows = Vec::new();
            for b in slices {
                rows.extend(parse_quote_body(b)?);
            }
            let session = rows.iter().map(|r| r.day.as_str()).max().unwrap_or("").to_string();
            let mut seen = HashSet::new();
            rows.retain(|r| r.day == session && seen.insert(r.symbol.clone()));
            Ok(Market { rows, session })
        })
        .map_err(pyo3::exceptions::PyValueError::new_err)
    }

    /// "YYYY-MM-DD" of the trading session the rows belong to ("" if empty).
    #[getter]
    fn session(&self) -> &str {
        &self.session
    }

    /// Top gainers ("up", biggest % rise first) and top losers ("down",
    /// biggest % fall first) with LTP in [min_price, max_price] and day
    /// volume >= min_volume. `limit` rows each. Symbols in `skip` are left out.
    #[pyo3(signature = (min_price=None, max_price=None, min_volume=0.0, limit=4, skip=HashSet::new()))]
    fn movers<'py>(
        &self,
        py: Python<'py>,
        min_price: Option<f64>,
        max_price: Option<f64>,
        min_volume: f64,
        limit: usize,
        skip: HashSet<String>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let kept: Vec<&Row> = self
            .rows
            .iter()
            .filter(|r| in_range(r.ltp, min_price, max_price) && r.volume >= min_volume && !skip.contains(&r.symbol))
            .collect();
        up_down(py, &kept, limit)
    }

    /// Most active: the `top` highest-volume and the `top` highest-traded-value
    /// stocks of the whole universe (picked before the price filter, like an
    /// exchange's most-active lists); of those with LTP in range, the `limit`
    /// biggest gainers ("up") and losers ("down"). Symbols in `skip` are left
    /// out first, so the next most active stocks take their places.
    #[pyo3(signature = (min_price=None, max_price=None, top=20, limit=4, skip=HashSet::new()))]
    fn most_active<'py>(
        &self,
        py: Python<'py>,
        min_price: Option<f64>,
        max_price: Option<f64>,
        top: usize,
        limit: usize,
        skip: HashSet<String>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let mut by_vol: Vec<&Row> = self.rows.iter().filter(|r| !skip.contains(&r.symbol)).collect();
        by_vol.sort_by(desc_by(|r| r.volume));
        let mut by_val: Vec<&Row> = by_vol.clone();
        by_val.sort_by(desc_by(|r| r.value));
        let mut seen = HashSet::new();
        let active: Vec<&Row> = by_vol
            .into_iter()
            .take(top)
            .chain(by_val.into_iter().take(top))
            .filter(|r| seen.insert(r.symbol.as_str()))
            .filter(|r| in_range(r.ltp, min_price, max_price))
            .collect();
        up_down(py, &active, limit)
    }

    /// Market breadth of the sweep: {advances, declines, unchanged, total}.
    fn breadth<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let adv = self.rows.iter().filter(|r| r.pct > 0.0).count();
        let dec = self.rows.iter().filter(|r| r.pct < 0.0).count();
        let d = PyDict::new(py);
        d.set_item("advances", adv)?;
        d.set_item("declines", dec)?;
        d.set_item("unchanged", self.rows.len() - adv - dec)?;
        d.set_item("total", self.rows.len())?;
        Ok(d)
    }
}

/// Raw body of Kite's /instruments/NFO CSV -> sorted list of the stocks (and
/// indices) that have futures: the `name` column of every NFO-FUT row.
#[pyfunction]
pub fn fno_underlyings<'py>(py: Python<'py>, body: &Bound<'py, PyBytes>) -> PyResult<Vec<String>> {
    let bytes = body.as_bytes();
    py.detach(|| -> Result<Vec<String>, String> {
        let mut rd = csv::ReaderBuilder::new().from_reader(bytes);
        let hdr = rd.headers().map_err(|e| e.to_string())?.clone();
        let col = |n: &str| hdr.iter().position(|h| h == n).ok_or(format!("instruments CSV has no {n} column"));
        let (c_seg, c_name) = (col("segment")?, col("name")?);
        let mut out = BTreeSet::new();
        for rec in rd.records() {
            let rec = rec.map_err(|e| e.to_string())?;
            if rec.get(c_seg) == Some("NFO-FUT") {
                let n = rec.get(c_name).unwrap_or("").trim();
                if !n.is_empty() {
                    out.insert(n.to_string());
                }
            }
        }
        Ok(out.into_iter().collect())
    })
    .map_err(pyo3::exceptions::PyValueError::new_err)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::with_py;
    use serde_json::{json, Value};

    const DAY: &str = "2026-12-21 15:29:59";

    /// One Kite /quote entry.
    fn q(ltp: f64, close: f64, vol: f64, avg: f64) -> Value {
        json!({"last_price": ltp, "volume": vol, "average_price": avg,
               "ohlc": {"open": close, "high": ltp.max(close), "low": ltp.min(close), "close": close},
               "last_trade_time": DAY, "upper_circuit_limit": close * 1.2, "lower_circuit_limit": close * 0.8})
    }

    /// A /quote reply body from (symbol, quote) pairs.
    fn body(items: &[(&str, Value)]) -> Vec<u8> {
        let data: serde_json::Map<String, Value> =
            items.iter().map(|(s, v)| (format!("NSE:{s}"), v.clone())).collect();
        serde_json::to_vec(&json!({"status": "success", "data": data})).unwrap()
    }

    fn market(py: Python<'_>, bodies: &[Vec<u8>]) -> Market {
        Market::py_new(py, bodies.iter().map(|b| PyBytes::new(py, b)).collect()).unwrap()
    }

    fn syms(d: &Bound<'_, PyDict>, side: &str) -> Vec<String> {
        d.get_item(side).unwrap().unwrap().cast_into::<PyList>().unwrap().iter()
            .map(|r| r.get_item("symbol").unwrap().extract::<String>().unwrap())
            .collect()
    }

    // ---- parsing one quote reply ----------------------------------------------

    #[test]
    fn parse_computes_change_value_and_strips_exchange() {
        let rows = parse_quote_body(&body(&[("ABC", q(105.0, 100.0, 1000.0, 102.0))])).unwrap();
        assert_eq!(rows.len(), 1);
        let r = &rows[0];
        assert_eq!(r.symbol, "ABC");
        assert_eq!(r.pct, 5.0);
        assert_eq!(r.change, 5.0);
        assert_eq!(r.value, 1000.0 * 102.0); // volume x average price
        assert_eq!(r.prev_close, 100.0);
        assert_eq!(r.day, "2026-12-21");
        assert_eq!(r.upper, Some(120.0));
    }

    #[test]
    fn parse_rounds_pct_to_two_places() {
        // (101 - 99) / 99 * 100 = 2.0202..
        let rows = parse_quote_body(&body(&[("X", q(101.0, 99.0, 10.0, 100.0))])).unwrap();
        assert_eq!(rows[0].pct, 2.02);
        assert_eq!(rows[0].change, 2.0);
    }

    #[test]
    fn parse_skips_untraded_and_incomplete_quotes() {
        let rows = parse_quote_body(&body(&[
            ("NOLTP", q(0.0, 100.0, 1000.0, 100.0)),
            ("NOVOL", q(100.0, 100.0, 0.0, 100.0)),
            ("NOCLOSE", q(100.0, 0.0, 1000.0, 100.0)),
            ("NOOHLC", json!({"last_price": 10.0, "volume": 5.0})),
            ("OK", q(100.0, 90.0, 5.0, 95.0)),
        ]))
        .unwrap();
        assert_eq!(rows.iter().map(|r| r.symbol.as_str()).collect::<Vec<_>>(), ["OK"]);
    }

    #[test]
    fn parse_falls_back_to_ltp_without_average_price_and_drops_zero_circuits() {
        let v = json!({"last_price": 50.0, "volume": 10.0, "average_price": 0.0,
                       "ohlc": {"close": 40.0}, "upper_circuit_limit": 0.0});
        let rows = parse_quote_body(&body(&[("X", v)])).unwrap();
        assert_eq!(rows[0].value, 500.0);
        assert_eq!(rows[0].upper, None);
        assert_eq!(rows[0].lower, None);
        assert_eq!(rows[0].day, "");
    }

    #[test]
    fn parse_rejects_error_reply_and_bad_json() {
        assert!(parse_quote_body(br#"{"status":"error","message":"Too many requests"}"#).is_err());
        assert!(parse_quote_body(b"<html>502</html>").is_err());
    }

    #[test]
    fn price_range_is_inclusive_and_optional() {
        assert!(in_range(400.0, Some(400.0), Some(3000.0)));
        assert!(in_range(3000.0, Some(400.0), Some(3000.0)));
        assert!(!in_range(399.99, Some(400.0), None));
        assert!(!in_range(3000.01, None, Some(3000.0)));
        assert!(in_range(1.0, None, None));
    }

    // ---- Market: session, movers, most active, breadth ----------------------

    #[test]
    fn market_keeps_only_newest_session_and_first_copy_of_a_symbol() {
        let mut old = q(120.0, 100.0, 1000.0, 110.0);
        old["last_trade_time"] = json!("2026-12-18 15:29:59"); // didn't trade today
        with_py(|py| {
            let m = market(py, &[
                body(&[("A", q(110.0, 100.0, 500.0, 105.0)), ("OLD", old)]),
                body(&[("A", q(90.0, 100.0, 500.0, 95.0))]), // duplicate: first wins
            ]);
            assert_eq!(m.session(), "2026-12-21");
            let d = m.movers(py, None, None, 0.0, 4, HashSet::new()).unwrap();
            assert_eq!(syms(&d, "up"), ["A"]);
            assert!(syms(&d, "down").is_empty());
        });
    }

    #[test]
    fn movers_rank_biggest_moves_first_and_respect_limit() {
        with_py(|py| {
            let m = market(py, &[body(&[
                ("G1", q(103.0, 100.0, 1e6, 100.0)),
                ("G2", q(110.0, 100.0, 1e6, 100.0)),
                ("G3", q(105.0, 100.0, 1e6, 100.0)),
                ("L1", q(99.0, 100.0, 1e6, 100.0)),
                ("L2", q(92.0, 100.0, 1e6, 100.0)),
                ("FLAT", q(100.0, 100.0, 1e6, 100.0)),
            ])]);
            let d = m.movers(py, None, None, 0.0, 2, HashSet::new()).unwrap();
            assert_eq!(syms(&d, "up"), ["G2", "G3"]);
            assert_eq!(syms(&d, "down"), ["L2", "L1"]);
            let all = m.movers(py, None, None, 0.0, 10, HashSet::new()).unwrap();
            let listed: Vec<String> = [syms(&all, "up"), syms(&all, "down")].concat();
            assert!(!listed.contains(&"FLAT".to_string()), "unchanged stocks are neither gainers nor losers");
        });
    }

    #[test]
    fn movers_apply_price_and_volume_filters() {
        with_py(|py| {
            let m = market(py, &[body(&[
                ("CHEAP", q(330.0, 300.0, 1e6, 300.0)),   // +10% but below min price
                ("DEAR", q(3300.0, 3000.0, 1e6, 3000.0)), // +10% but above max price
                ("THIN", q(1100.0, 1000.0, 100.0, 1000.0)), // +10% but low volume
                ("OK", q(1010.0, 1000.0, 1e6, 1000.0)),   // +1%
            ])]);
            let d = m.movers(py, Some(400.0), Some(3000.0), 200_000.0, 4, HashSet::new()).unwrap();
            assert_eq!(syms(&d, "up"), ["OK"]);
        });
    }

    #[test]
    fn movers_break_ties_by_volume_then_symbol() {
        with_py(|py| {
            let m = market(py, &[body(&[
                ("B", q(105.0, 100.0, 1000.0, 100.0)),
                ("A", q(105.0, 100.0, 1000.0, 100.0)),
                ("C", q(105.0, 100.0, 5000.0, 100.0)),
            ])]);
            let d = m.movers(py, None, None, 0.0, 4, HashSet::new()).unwrap();
            assert_eq!(syms(&d, "up"), ["C", "A", "B"]);
        });
    }

    #[test]
    fn most_active_picks_by_volume_and_value_before_price_filter() {
        with_py(|py| {
            let m = market(py, &[body(&[
                ("VOL", q(101.0, 100.0, 9e6, 100.0)),       // top volume
                ("VAL", q(2040.0, 2000.0, 1e6, 2000.0)),    // top traded value (2e9), +2%
                ("BIGVOL_CHEAP", q(55.0, 50.0, 8e6, 50.0)), // 2nd by volume, below min price
                ("QUIET", q(150.0, 100.0, 1000.0, 120.0)),  // +50%, but not active
                ("DOWN", q(950.0, 1000.0, 1.5e6, 1000.0)),  // 2nd by value
            ])]);
            let d = m.most_active(py, Some(100.0), None, 2, 4, HashSet::new()).unwrap();
            // active pool = top-2 volume {VOL, BIGVOL_CHEAP} + top-2 value {VAL, DOWN};
            // BIGVOL_CHEAP then fails the price filter; QUIET is never in the pool.
            assert_eq!(syms(&d, "up"), ["VAL", "VOL"]);
            assert_eq!(syms(&d, "down"), ["DOWN"]);
        });
    }

    #[test]
    fn skipped_symbols_make_room_for_the_next_ones() {
        with_py(|py| {
            let m = market(py, &[body(&[
                ("BIG", q(105.0, 100.0, 9e6, 100.0)),
                ("MID", q(103.0, 100.0, 8e6, 100.0)),
                ("SMALL", q(102.0, 100.0, 7e6, 100.0)),
            ])]);
            let skip = || HashSet::from(["BIG".to_string()]);
            assert_eq!(syms(&m.movers(py, None, None, 0.0, 2, skip()).unwrap(), "up"), ["MID", "SMALL"]);
            // top 1 by volume and value is BIG; skipped, it is MID
            assert_eq!(syms(&m.most_active(py, None, None, 1, 4, skip()).unwrap(), "up"), ["MID"]);
        });
    }

    #[test]
    fn breadth_counts_advances_declines_unchanged() {
        with_py(|py| {
            let m = market(py, &[body(&[
                ("U1", q(101.0, 100.0, 1.0, 100.0)),
                ("U2", q(102.0, 100.0, 1.0, 100.0)),
                ("D1", q(99.0, 100.0, 1.0, 100.0)),
                ("F1", q(100.0, 100.0, 1.0, 100.0)),
            ])]);
            let b = m.breadth(py).unwrap();
            let get = |k: &str| b.get_item(k).unwrap().unwrap().extract::<usize>().unwrap();
            assert_eq!((get("advances"), get("declines"), get("unchanged"), get("total")), (2, 1, 1, 4));
        });
    }

    #[test]
    fn empty_and_failed_sweeps() {
        with_py(|py| {
            let m = market(py, &[]);
            assert_eq!(m.session(), "");
            assert!(syms(&m.movers(py, None, None, 0.0, 4, HashSet::new()).unwrap(), "up").is_empty());
            let bad = Market::py_new(py, vec![PyBytes::new(py, br#"{"status":"error"}"#)]);
            assert!(bad.is_err(), "one failed quote call fails the whole sweep");
        });
    }

    // ---- F&O universe ---------------------------------------------------------

    #[test]
    fn fno_underlyings_lists_each_future_name_once_sorted() {
        let csv = "instrument_token,tradingsymbol,name,segment\n\
                   1,RELIANCE26DECFUT,RELIANCE,NFO-FUT\n\
                   2,RELIANCE27JANFUT,RELIANCE,NFO-FUT\n\
                   3,INFY26DECFUT,INFY,NFO-FUT\n\
                   4,TCS26DEC4000CE,TCS,NFO-OPT\n\
                   5,BLANK26DECFUT, ,NFO-FUT\n";
        with_py(|py| {
            let out = fno_underlyings(py, &PyBytes::new(py, csv.as_bytes())).unwrap();
            assert_eq!(out, ["INFY", "RELIANCE"]);
            assert!(fno_underlyings(py, &PyBytes::new(py, b"a,b\n1,2\n")).is_err());
        });
    }
}
