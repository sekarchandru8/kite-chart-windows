//! Day P&L after Zerodha charges (the "Zerodha Brokerage" window).
//!
//! Equity rates from zerodha.com/charges (checked on RATES_CHECKED). They change
//! now and then: when this date is over 6 months old the Brokerage window and
//! the Floorplan say so. After comparing with that page, update any rate that
//! changed (and the tests' figures below), then RATES_CHECKED.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashMap;

use crate::pyfloat::{opt_str, py_round, py_round0, py_sum};

/// The day the rates below were last compared with zerodha.com/charges.
pub const RATES_CHECKED: &str = "2026-12-21";

const BRK_INTRADAY_PCT: f64 = 0.0003; // 0.03% or ₹20 per executed order, whichever is lower
const BRK_ORDER_CAP: f64 = 20.0;
const STT_INTRADAY: f64 = 0.00025; // sell side only
const STT_DELIVERY: f64 = 0.001; // buy and sell
const SEBI_RATE: f64 = 10.0 / 1e7; // ₹10 per crore
const STAMP_INTRADAY: f64 = 0.00003; // buy side only
const STAMP_DELIVERY: f64 = 0.00015; // buy side only
const GST_RATE: f64 = 0.18; // on brokerage + transaction + SEBI charges
const DP_PER_SCRIP: f64 = 15.34; // delivery sell, once per scrip per day (GST included)

fn txn_rate(exch: Option<&str>) -> Option<f64> {
    match exch {
        Some("NSE") => Some(0.0000307),
        Some("BSE") => Some(0.0000375),
        _ => None,
    }
}

const KEYS: [&str; 7] = ["brokerage", "stt", "txn", "sebi", "stamp", "dp", "gst"];

/// Charges on one leg, in KEYS order.
fn charges(txn: f64, bv: f64, sv: f64, orders: &[f64], intraday: bool) -> [f64; 7] {
    let turnover = bv + sv;
    let brokerage = if intraday {
        py_sum(orders.iter().map(|v| BRK_ORDER_CAP.min(v * BRK_INTRADAY_PCT)))
    } else {
        0.0
    };
    let stt = if intraday { sv * STT_INTRADAY } else { turnover * STT_DELIVERY };
    let t = turnover * txn;
    let sebi = turnover * SEBI_RATE;
    let stamp = bv * if intraday { STAMP_INTRADAY } else { STAMP_DELIVERY };
    let gst = (brokerage + t + sebi) * GST_RATE;
    [brokerage, stt, t, sebi, stamp, 0.0, gst]
}

#[derive(Default)]
struct Group {
    bq: i64,
    bv: f64,
    sq: i64,
    sv: f64,
    orders: Vec<(bool, f64)>, // brokerage is per order: (is_buy, value)
}

fn show(v: &Option<String>) -> &str {
    v.as_deref().unwrap_or("None")
}

/// Consolidate today's trades per stock into gross P&L, Zerodha charges and
/// net P&L. P&L counts only quantity both bought and sold today; charges count
/// every executed trade, since that is what the contract note bills.
#[pyfunction]
pub fn brokerage_report<'py>(py: Python<'py>, trades: Vec<Bound<'py, PyDict>>) -> PyResult<Bound<'py, PyDict>> {
    let builtins = py.import("builtins")?;
    let (py_int, py_float) = (builtins.getattr("int")?, builtins.getattr("float")?);

    type Key = (Option<String>, Option<String>, Option<String>);
    let mut keys: Vec<Key> = Vec::new();
    let mut groups: HashMap<Key, (Group, Bound<'py, PyDict>)> = HashMap::new();
    for t in &trades {
        let key: Key = (
            opt_str(t.get_item("exchange")?)?,
            opt_str(t.get_item("tradingsymbol")?)?,
            opt_str(t.get_item("product")?)?,
        );
        let (g, order_idx) = groups.entry(key.clone()).or_insert_with(|| {
            keys.push(key); // first trade of this stock: remember the order seen
            (Group::default(), PyDict::new(py))
        });
        // int(t.get("quantity") or 0), float(t.get("average_price") or 0)
        let qty: i64 = match t.get_item("quantity")? {
            Some(v) if v.is_truthy()? => py_int.call1((v,))?.extract()?,
            _ => 0,
        };
        let avg: f64 = match t.get_item("average_price")? {
            Some(v) if v.is_truthy()? => py_float.call1((v,))?.extract()?,
            _ => 0.0,
        };
        let val = qty as f64 * avg;
        let buy = t.get_item("transaction_type")?.map(|v| v.eq("BUY")).transpose()?.unwrap_or(false);
        if buy {
            g.bq += qty;
            g.bv += val;
        } else {
            g.sq += qty;
            g.sv += val;
        }
        let oid = t.get_item("order_id")?.unwrap_or_else(|| py.None().into_bound(py));
        match order_idx.get_item(&oid)? {
            Some(i) => g.orders[i.extract::<usize>()?].1 += val,
            None => {
                order_idx.set_item(&oid, g.orders.len())?;
                g.orders.push((buy, val));
            }
        }
    }

    // Python: sorted(groups.items(), key=lambda kv: kv[0][1] or "") — stable.
    keys.sort_by(|a, b| a.1.as_deref().unwrap_or("").cmp(b.1.as_deref().unwrap_or("")));

    let rows = PyList::empty(py);
    let skipped = PyList::empty(py);
    let mut dp_scrips: Vec<Option<String>> = Vec::new();
    let (mut gross_all, mut charges_all, mut net_all) = (Vec::new(), Vec::new(), Vec::new());

    for key in &keys {
        let (exch, sym, product) = key;
        let g = &groups[key].0;
        let Some(txn) = txn_rate(exch.as_deref()) else {
            skipped.append(format!("{}:{}", show(exch), show(sym)))?; // F&O / commodity: different rate card
            continue;
        };
        let matched = g.bq.min(g.sq);
        let mis = product.as_deref() == Some("MIS");
        let intraday;
        let mut ch = if mis {
            intraday = true;
            let orders: Vec<f64> = g.orders.iter().map(|o| o.1).collect();
            charges(txn, g.bv, g.sv, &orders, true)
        } else {
            // Delivery bought and sold the same day is billed as intraday
            // (brokerage, STT, stamp); only the rest pays delivery rates.
            let fb = if g.bq != 0 { matched as f64 / g.bq as f64 } else { 0.0 };
            let fs = if g.sq != 0 { matched as f64 / g.sq as f64 } else { 0.0 };
            intraday = matched > 0;
            let orders: Vec<f64> = g.orders.iter().map(|&(b, v)| v * if b { fb } else { fs }).collect();
            let same = charges(txn, g.bv * fb, g.sv * fs, &orders, true);
            let rest = charges(txn, g.bv * (1.0 - fb), g.sv * (1.0 - fs), &[], false);
            let mut ch = [0.0; 7];
            for i in 0..7 {
                ch[i] = same[i] + rest[i];
            }
            // DP is charged when shares leave the demat, i.e. a sale from holdings.
            if g.sq > matched && !dp_scrips.contains(sym) {
                dp_scrips.push(sym.clone());
                ch[5] = DP_PER_SCRIP;
            }
            ch
        };
        ch[1] = py_round0(ch[1]); // STT is billed rounded to the rupee, per scrip
        let total = py_sum(ch);

        let gross = if matched != 0 {
            matched as f64 * (g.sv / g.sq as f64 - g.bv / g.bq as f64)
        } else {
            0.0
        };
        let open_qty = g.bq - g.sq;
        let note = if open_qty > 0 {
            format!("{open_qty} bought, not sold today: left out of P&L")
        } else if open_qty < 0 && mis {
            format!("{} sold short, not covered: left out of P&L", -open_qty)
        } else if open_qty < 0 {
            format!("{} sold from holdings: buy price not in today's trades", -open_qty)
        } else {
            String::new()
        };

        let breakdown = PyDict::new(py);
        for (k, v) in KEYS.iter().zip(ch) {
            breakdown.set_item(*k, py_round(v, 2))?;
        }
        let (gross_r, charges_r, net_r) = (py_round(gross, 2), py_round(total, 2), py_round(gross - total, 2));
        gross_all.push(gross_r);
        charges_all.push(charges_r);
        net_all.push(net_r);

        let row = PyDict::new(py);
        row.set_item("symbol", sym)?;
        row.set_item("exchange", exch)?;
        row.set_item(
            "product",
            if mis {
                "Intraday"
            } else if intraday {
                "Delivery (same-day: intraday rates)"
            } else {
                "Delivery"
            },
        )?;
        row.set_item("buy_qty", g.bq)?;
        row.set_item("buy_avg", (g.bq != 0).then(|| py_round(g.bv / g.bq as f64, 2)))?;
        row.set_item("sell_qty", g.sq)?;
        row.set_item("sell_avg", (g.sq != 0).then(|| py_round(g.sv / g.sq as f64, 2)))?;
        row.set_item("gross", gross_r)?;
        row.set_item("charges", charges_r)?;
        row.set_item("breakdown", breakdown)?;
        row.set_item("net", net_r)?;
        row.set_item("note", note)?;
        rows.append(row)?;
    }

    let out = PyDict::new(py);
    out.set_item("rows", rows)?;
    out.set_item("skipped", skipped)?;
    out.set_item("gross", py_round(py_sum(gross_all), 2))?;
    out.set_item("charges", py_round(py_sum(charges_all), 2))?;
    out.set_item("net", py_round(py_sum(net_all), 2))?;
    out.set_item("rates_checked", RATES_CHECKED)?;
    Ok(out)
}

#[cfg(test)]
mod tests {
    //! Expected figures are worked out by hand from the rate card above
    //! (Zerodha equity charges), not taken from this code's output.
    use super::*;
    use crate::with_py;

    /// One executed trade, shaped like Kite's /trades reply.
    fn trade<'py>(py: Python<'py>, exch: &str, sym: &str, product: &str, side: &str,
                  qty: i64, price: f64, order_id: &str) -> Bound<'py, PyDict> {
        let d = PyDict::new(py);
        d.set_item("exchange", exch).unwrap();
        d.set_item("tradingsymbol", sym).unwrap();
        d.set_item("product", product).unwrap();
        d.set_item("transaction_type", side).unwrap();
        d.set_item("quantity", qty).unwrap();
        d.set_item("average_price", price).unwrap();
        d.set_item("order_id", order_id).unwrap();
        d
    }

    fn f(d: &Bound<'_, PyDict>, k: &str) -> f64 {
        d.get_item(k).unwrap().unwrap().extract().unwrap()
    }
    fn s(d: &Bound<'_, PyDict>, k: &str) -> String {
        d.get_item(k).unwrap().unwrap().extract().unwrap()
    }
    fn rows<'py>(out: &Bound<'py, PyDict>) -> Vec<Bound<'py, PyDict>> {
        out.get_item("rows").unwrap().unwrap().extract().unwrap()
    }
    fn brk<'py>(row: &Bound<'py, PyDict>) -> Bound<'py, PyDict> {
        row.get_item("breakdown").unwrap().unwrap().cast_into().unwrap()
    }

    #[test]
    fn intraday_round_trip() {
        // MIS NSE: buy 100 @ 500 (₹50,000), sell 100 @ 510 (₹51,000)
        //   brokerage  min(20, 0.03% x 50,000 = 15) + min(20, 15.30)  = 30.30
        //   STT        0.025% x 51,000 = 12.75 -> billed rounded       = 13
        //   txn        0.00307% x 1,01,000                             = 3.1007
        //   SEBI       ₹10/crore x 1,01,000                            = 0.101
        //   stamp      0.003% x 50,000 (buy side)                      = 1.50
        //   GST        18% x (30.30 + 3.1007 + 0.101)                  = 6.0303
        //   total 54.03; gross 100 x 10 = 1,000; net 945.97
        with_py(|py| {
            let out = brokerage_report(py, vec![
                trade(py, "NSE", "ABC", "MIS", "BUY", 100, 500.0, "1"),
                trade(py, "NSE", "ABC", "MIS", "SELL", 100, 510.0, "2"),
            ]).unwrap();
            let r = &rows(&out)[0];
            let b = brk(r);
            assert_eq!((f(&b, "brokerage"), f(&b, "stt"), f(&b, "txn"), f(&b, "sebi")), (30.3, 13.0, 3.1, 0.1));
            assert_eq!((f(&b, "stamp"), f(&b, "dp"), f(&b, "gst")), (1.5, 0.0, 6.03));
            assert_eq!((f(r, "gross"), f(r, "charges"), f(r, "net")), (1000.0, 54.03, 945.97));
            assert_eq!(s(r, "product"), "Intraday");
            assert_eq!((f(r, "buy_avg"), f(r, "sell_avg")), (500.0, 510.0));
            assert_eq!(s(r, "note"), "");
            assert_eq!((f(&out, "gross"), f(&out, "charges"), f(&out, "net")), (1000.0, 54.03, 945.97));
        });
    }

    #[test]
    fn brokerage_is_capped_at_20_per_order_not_per_fill() {
        // Buy order "A" fills twice at ₹10 lakh each: one order -> one ₹20 cap
        // (not 2 x 20). Sell order "B" (₹20 lakh) -> ₹20. Total brokerage 40.
        with_py(|py| {
            let out = brokerage_report(py, vec![
                trade(py, "NSE", "BIG", "MIS", "BUY", 1000, 1000.0, "A"),
                trade(py, "NSE", "BIG", "MIS", "BUY", 1000, 1000.0, "A"),
                trade(py, "NSE", "BIG", "MIS", "SELL", 2000, 1000.0, "B"),
            ]).unwrap();
            assert_eq!(f(&brk(&rows(&out)[0]), "brokerage"), 40.0);
        });
    }

    #[test]
    fn delivery_buy_only_pays_delivery_rates_and_no_pnl() {
        // CNC buy 10 @ 1,000 (₹10,000), kept overnight:
        //   brokerage 0; STT 0.1% = 10; txn 0.307; SEBI 0.01; stamp 0.015% = 1.50;
        //   GST 18% x (0.307 + 0.01) = 0.057; total 11.87
        with_py(|py| {
            let out = brokerage_report(py, vec![trade(py, "NSE", "HOLD", "CNC", "BUY", 10, 1000.0, "1")]).unwrap();
            let r = &rows(&out)[0];
            let b = brk(r);
            assert_eq!((f(&b, "brokerage"), f(&b, "stt"), f(&b, "stamp"), f(&b, "dp")), (0.0, 10.0, 1.5, 0.0));
            assert_eq!((f(r, "gross"), f(r, "charges"), f(r, "net")), (0.0, 11.87, -11.87));
            assert_eq!(s(r, "product"), "Delivery");
            assert_eq!(s(r, "note"), "10 bought, not sold today: left out of P&L");
        });
    }

    #[test]
    fn sale_from_holdings_pays_dp_once_per_scrip() {
        // CNC sell 10 @ 1,000 from holdings: STT 10 + txn 0.307 + SEBI 0.01 +
        // DP 15.34 + GST 0.057 = 25.71. The same scrip sold on BSE as well pays
        // no second DP charge.
        with_py(|py| {
            let out = brokerage_report(py, vec![
                trade(py, "NSE", "SOLD", "CNC", "SELL", 10, 1000.0, "1"),
                trade(py, "BSE", "SOLD", "CNC", "SELL", 1, 1000.0, "2"),
            ]).unwrap();
            let rs = rows(&out);
            assert_eq!(f(&brk(&rs[0]), "dp"), 15.34);
            assert_eq!(f(&rs[0], "charges"), 25.71);
            assert_eq!(f(&brk(&rs[1]), "dp"), 0.0);
            assert_eq!(s(&rs[0], "note"), "10 sold from holdings: buy price not in today's trades");
        });
    }

    #[test]
    fn same_day_delivery_is_billed_at_intraday_rates() {
        // CNC buy 10 @ 1,000 and sell 10 @ 1,010 the same day:
        //   brokerage 3.00 + 3.03 = 6.03; STT 0.025% x 10,100 = 2.525 -> 3;
        //   txn 0.617; SEBI 0.0201; stamp 0.003% x 10,000 = 0.30;
        //   GST 18% x (6.03 + 0.617 + 0.0201) = 1.20; total 11.17;
        //   gross 100; net 88.83
        with_py(|py| {
            let out = brokerage_report(py, vec![
                trade(py, "NSE", "SWING", "CNC", "BUY", 10, 1000.0, "1"),
                trade(py, "NSE", "SWING", "CNC", "SELL", 10, 1010.0, "2"),
            ]).unwrap();
            let r = &rows(&out)[0];
            let b = brk(r);
            assert_eq!((f(&b, "brokerage"), f(&b, "stt"), f(&b, "stamp"), f(&b, "gst")), (6.03, 3.0, 0.3, 1.2));
            assert_eq!((f(r, "gross"), f(r, "charges"), f(r, "net")), (100.0, 11.17, 88.83));
            assert_eq!(s(r, "product"), "Delivery (same-day: intraday rates)");
        });
    }

    #[test]
    fn uncovered_short_is_left_out_of_pnl() {
        with_py(|py| {
            let out = brokerage_report(py, vec![trade(py, "NSE", "SHORT", "MIS", "SELL", 5, 200.0, "1")]).unwrap();
            let r = &rows(&out)[0];
            assert_eq!(f(r, "gross"), 0.0);
            assert_eq!(s(r, "note"), "5 sold short, not covered: left out of P&L");
        });
    }

    #[test]
    fn non_equity_exchanges_are_skipped_and_rows_sorted_with_totals() {
        with_py(|py| {
            let out = brokerage_report(py, vec![
                trade(py, "NFO", "NIFTY26DECFUT", "NRML", "BUY", 75, 24000.0, "1"),
                trade(py, "NSE", "ZED", "MIS", "BUY", 100, 500.0, "2"),
                trade(py, "NSE", "ZED", "MIS", "SELL", 100, 510.0, "3"),
                trade(py, "NSE", "ABC", "MIS", "BUY", 100, 500.0, "4"),
                trade(py, "NSE", "ABC", "MIS", "SELL", 100, 510.0, "5"),
            ]).unwrap();
            let skipped: Vec<String> = out.get_item("skipped").unwrap().unwrap().extract().unwrap();
            assert_eq!(skipped, ["NFO:NIFTY26DECFUT"]);
            let rs = rows(&out);
            assert_eq!(rs.iter().map(|r| s(r, "symbol")).collect::<Vec<_>>(), ["ABC", "ZED"]);
            // two identical round trips of the intraday example
            assert_eq!((f(&out, "gross"), f(&out, "charges"), f(&out, "net")), (2000.0, 108.06, 1891.94));
        });
    }

    #[test]
    fn empty_day() {
        with_py(|py| {
            let out = brokerage_report(py, vec![]).unwrap();
            assert!(rows(&out).is_empty());
            assert_eq!((f(&out, "gross"), f(&out, "charges"), f(&out, "net")), (0.0, 0.0, 0.0));
            assert_eq!(s(&out, "rates_checked"), RATES_CHECKED);
        });
    }

    #[test]
    fn rates_checked_is_a_real_past_date() {
        // YYYY-MM-DD, so the Python side can work out how old the check is.
        let p: Vec<u32> = RATES_CHECKED.split('-').map(|x| x.parse().unwrap()).collect();
        assert_eq!((RATES_CHECKED.len(), p.len()), (10, 3));
        assert!((2024..2100).contains(&p[0]) && (1..=12).contains(&p[1]) && (1..=31).contains(&p[2]));
    }
}
