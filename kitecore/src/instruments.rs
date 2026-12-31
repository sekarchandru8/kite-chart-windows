//! Kite's NSE instrument dump -> symbol/token map and the page-2 search index.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashMap;
use crate::pyfloat::opt_str;

/// Sorted (tradingsymbol, company name) list behind the search box.
#[pyclass(frozen)]
pub struct SymbolIndex {
    entries: Vec<(String, String)>,
    upper: Vec<(String, String)>,
}

impl SymbolIndex {
    fn new(mut entries: Vec<(String, String)>) -> Self {
        entries.sort();
        let upper = entries.iter().map(|(s, n)| (s.to_uppercase(), n.to_uppercase())).collect();
        SymbolIndex { entries, upper }
    }
}

#[pymethods]
impl SymbolIndex {
    #[new]
    #[pyo3(signature = (entries=Vec::new()))]
    fn py_new(entries: Vec<(String, String)>) -> Self {
        SymbolIndex::new(entries)
    }

    /// Company name for an exact ticker ("" if unknown). Binary search: the
    /// entries are sorted by ticker.
    fn name_of(&self, symbol: &str) -> String {
        match self.entries.binary_search_by(|(s, _)| s.as_str().cmp(symbol)) {
            Ok(i) => self.entries[i].1.clone(),
            Err(_) => {
                // Duplicate tickers sort by name too; fall back to a scan.
                self.entries.iter().find(|(s, _)| s == symbol).map(|(_, n)| n.clone()).unwrap_or_default()
            }
        }
    }

    /// Tickers whose company name contains any of `name_words` or whose
    /// ticker ends with any of `symbol_ends` (case-insensitive): used to
    /// keep exchange-traded funds out of the market lists.
    fn matching(&self, name_words: Vec<String>, symbol_ends: Vec<String>) -> Vec<String> {
        let words: Vec<String> = name_words.iter().map(|w| w.to_uppercase()).collect();
        let ends: Vec<String> = symbol_ends.iter().map(|w| w.to_uppercase()).collect();
        self.entries
            .iter()
            .zip(&self.upper)
            .filter(|(_, (us, un))| {
                let padded = format!(" {un} ");
                words.iter().any(|w| padded.contains(w.as_str())) || ends.iter().any(|e| us.ends_with(e.as_str()))
            })
            .map(|((s, _), _)| s.clone())
            .collect()
    }

    /// Match typed text against ticker and company name; ticker-prefix hits
    /// rank first. Returns [{symbol, name}, ...].
    #[pyo3(signature = (query, limit=12))]
    fn search<'py>(&self, py: Python<'py>, query: &str, limit: usize) -> PyResult<Bound<'py, PyList>> {
        let q = query.trim().to_uppercase();
        let out = PyList::empty(py);
        if q.is_empty() {
            return Ok(out);
        }
        let mut starts = Vec::new();
        let mut contains = Vec::new();
        for (i, (u, un)) in self.upper.iter().enumerate() {
            if u.starts_with(&q) {
                starts.push(i);
            } else if u.contains(&q) || (!un.is_empty() && un.contains(&q)) {
                contains.push(i);
            }
            if starts.len() >= limit {
                break;
            }
        }
        for i in starts.into_iter().chain(contains).take(limit) {
            let (s, n) = &self.entries[i];
            let d = PyDict::new(py);
            d.set_item("symbol", s)?;
            d.set_item("name", n)?;
            out.append(d)?;
        }
        Ok(out)
    }
}

/// From `kite.instruments("NSE")`: ({"NSE:SYM": token}, SymbolIndex).
/// NSE cash segment only; on a ticker collision the real equity ("EQ") wins.
#[pyfunction]
pub fn build_instruments<'py>(
    py: Python<'py>,
    rows: Vec<Bound<'py, PyDict>>,
) -> PyResult<(Bound<'py, PyDict>, SymbolIndex)> {
    struct Entry<'py> {
        token: Bound<'py, PyAny>,
        itype: Option<String>,
        name: String,
    }
    let mut order: Vec<String> = Vec::new();
    let mut map: HashMap<String, Entry> = HashMap::new();
    for r in &rows {
        let seg = r.get_item("segment")?;
        if let Some(seg) = seg {
            if !seg.is_none() && !seg.eq("NSE")? {
                continue;
            }
        }
        let sym = r
            .get_item("tradingsymbol")?
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("tradingsymbol"))?;
        let key = format!("NSE:{}", sym.str()?);
        let itype = match r.get_item("instrument_type")? {
            None => Some(String::new()),
            v => opt_str(v)?,
        };
        let is_eq = itype.as_deref() == Some("EQ");
        if let Some(e) = map.get(&key) {
            if e.itype.as_deref() == Some("EQ") && !is_eq {
                continue;
            }
        } else {
            order.push(key.clone());
        }
        let name = match r.get_item("name")? {
            Some(n) if n.is_truthy()? => n.str()?.to_string().trim().to_string(),
            _ => String::new(),
        };
        let token = r
            .get_item("instrument_token")?
            .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("instrument_token"))?;
        map.insert(key, Entry { token, itype, name });
    }
    let mapping = PyDict::new(py);
    let mut entries = Vec::with_capacity(order.len());
    for key in &order {
        let e = &map[key];
        mapping.set_item(key, &e.token)?;
        entries.push((key[4..].to_string(), e.name.clone()));
    }
    Ok((mapping, SymbolIndex::new(entries)))
}

/// One instrument row as Kite's CSV dump has it.
struct CsvRow {
    token: i64,
    symbol: String,
    itype: String,
    segment: String,
    name: String,
}

fn parse_instruments_csv(body: &[u8]) -> Result<Vec<CsvRow>, String> {
    let mut rd = csv::ReaderBuilder::new().from_reader(body);
    let hdr = rd.headers().map_err(|e| e.to_string())?.clone();
    let col = |n: &str| hdr.iter().position(|h| h == n).ok_or(format!("instruments CSV has no {n} column"));
    let (c_tok, c_sym, c_type, c_seg, c_name) =
        (col("instrument_token")?, col("tradingsymbol")?, col("instrument_type")?, col("segment")?, col("name")?);
    let mut out = Vec::new();
    for rec in rd.records() {
        let rec = rec.map_err(|e| e.to_string())?;
        let get = |i: usize| rec.get(i).unwrap_or("");
        out.push(CsvRow {
            token: get(c_tok).trim().parse().map_err(|_| format!("bad instrument_token {:?}", get(c_tok)))?,
            symbol: get(c_sym).to_string(),
            itype: get(c_type).to_string(),
            segment: get(c_seg).to_string(),
            name: get(c_name).trim().to_string(),
        });
    }
    Ok(out)
}

/// Raw body of Kite's /instruments/NSE CSV -> ({"NSE:SYM": token}, SymbolIndex).
/// Same rules as build_instruments, but the CSV is parsed here without the GIL
/// (kiteconnect's csv.DictReader + per-row conversions are skipped entirely).
#[pyfunction]
pub fn instruments_from_csv<'py>(
    py: Python<'py>,
    body: &Bound<'py, pyo3::types::PyBytes>,
) -> PyResult<(Bound<'py, PyDict>, SymbolIndex)> {
    let bytes = body.as_bytes();
    let (order, map) = py
        .detach(|| -> Result<_, String> {
            let rows = parse_instruments_csv(bytes)?;
            let mut order: Vec<String> = Vec::new();
            let mut map: HashMap<String, (i64, bool, String)> = HashMap::new(); // key -> (token, is_eq, name)
            for r in rows {
                if r.segment != "NSE" {
                    continue; // NSE cash segment only
                }
                let key = format!("NSE:{}", r.symbol);
                let is_eq = r.itype == "EQ";
                match map.get(&key) {
                    Some(e) if e.1 && !is_eq => continue, // keep the real equity
                    Some(_) => {}
                    None => order.push(key.clone()),
                }
                map.insert(key, (r.token, is_eq, r.name));
            }
            Ok((order, map))
        })
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let mapping = PyDict::new(py);
    let mut entries = Vec::with_capacity(order.len());
    for key in &order {
        let (token, _, name) = &map[key];
        mapping.set_item(key, token)?;
        entries.push((key[4..].to_string(), name.clone()));
    }
    let index = py.detach(|| SymbolIndex::new(entries));
    Ok((mapping, index))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::with_py;
    use pyo3::types::PyBytes;

    const HEADER: &str = "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange";

    /// Kite instrument CSV from (token, symbol, name, type, segment) rows.
    fn csv(rows: &[(i64, &str, &str, &str, &str)]) -> Vec<u8> {
        let mut s = String::from(HEADER);
        for (tok, sym, name, ty, seg) in rows {
            s.push_str(&format!("\n{tok},0,{sym},\"{name}\",0,,0,0.05,1,{ty},{seg},NSE"));
        }
        s.into_bytes()
    }

    /// The same rows as kite.instruments() dicts, for build_instruments.
    fn dicts<'py>(py: Python<'py>, rows: &[(i64, &str, &str, &str, &str)]) -> Vec<Bound<'py, PyDict>> {
        rows.iter().map(|(tok, sym, name, ty, seg)| {
            let d = PyDict::new(py);
            d.set_item("instrument_token", tok).unwrap();
            d.set_item("tradingsymbol", sym).unwrap();
            d.set_item("name", name).unwrap();
            d.set_item("instrument_type", ty).unwrap();
            d.set_item("segment", seg).unwrap();
            d
        }).collect()
    }

    fn tokens(m: &Bound<'_, PyDict>) -> Vec<(String, i64)> {
        m.iter().map(|(k, v)| (k.extract().unwrap(), v.extract().unwrap())).collect()
    }

    fn found(py: Python<'_>, idx: &SymbolIndex, q: &str, limit: usize) -> Vec<String> {
        idx.search(py, q, limit).unwrap().iter()
            .map(|d| d.get_item("symbol").unwrap().extract().unwrap())
            .collect()
    }

    fn index(pairs: &[(&str, &str)]) -> SymbolIndex {
        SymbolIndex::new(pairs.iter().map(|(s, n)| (s.to_string(), n.to_string())).collect())
    }

    const ROWS: &[(i64, &str, &str, &str, &str)] = &[
        (738561, "RELIANCE", "RELIANCE INDUSTRIES", "EQ", "NSE"),
        (999001, "RELIANCE", "RELIANCE (other series)", "BE", "NSE"), // after EQ: ignored
        (111111, "SGBX", "GOLD BOND", "GB", "NSE"),
        (222222, "SGBX", "GOLD BOND EQ", "EQ", "NSE"),                // EQ replaces the earlier row
        (256265, "NIFTY 50", "  NIFTY 50  ", "EQ", "INDICES"),        // not the cash segment
        (408065, "INFY", "INFOSYS", "EQ", "NSE"),
    ];

    #[test]
    fn csv_keeps_nse_cash_and_prefers_the_equity_row() {
        with_py(|py| {
            let (map, idx) = instruments_from_csv(py, &PyBytes::new(py, &csv(ROWS))).unwrap();
            assert_eq!(tokens(&map), [("NSE:RELIANCE".into(), 738561), ("NSE:SGBX".into(), 222222),
                                      ("NSE:INFY".into(), 408065)]);
            assert_eq!(idx.name_of("SGBX"), "GOLD BOND EQ");
            assert_eq!(idx.name_of("NIFTY 50"), "");
        });
    }

    #[test]
    fn csv_and_dict_paths_agree() {
        // instruments_from_csv is the fast path; build_instruments the fallback.
        with_py(|py| {
            let (a, ia) = instruments_from_csv(py, &PyBytes::new(py, &csv(ROWS))).unwrap();
            let (b, ib) = build_instruments(py, dicts(py, ROWS)).unwrap();
            assert_eq!(tokens(&a), tokens(&b));
            assert_eq!(ia.entries, ib.entries);
        });
    }

    #[test]
    fn names_are_trimmed() {
        with_py(|py| {
            let (_, idx) = instruments_from_csv(py, &PyBytes::new(py, &csv(&[(1, "ABC", "  ABC LTD  ", "EQ", "NSE")]))).unwrap();
            assert_eq!(idx.name_of("ABC"), "ABC LTD");
        });
    }

    #[test]
    fn bad_csv_is_an_error() {
        with_py(|py| {
            assert!(instruments_from_csv(py, &PyBytes::new(py, b"tradingsymbol,name\nA,B")).is_err(), "missing columns");
            let bad_token = String::from_utf8(csv(&[(1, "A", "A", "EQ", "NSE")])).unwrap().replacen("\n1,", "\nx1,", 1);
            assert!(instruments_from_csv(py, &PyBytes::new(py, bad_token.as_bytes())).is_err(), "bad token");
        });
    }

    // ---- search box -----------------------------------------------------------

    #[test]
    fn ticker_prefix_hits_come_before_other_matches() {
        let idx = index(&[("INFY", "INFOSYS"), ("NAUKRI", "INFO EDGE (INDIA)"), ("INFIBEAM", "INFIBEAM AVENUES"),
                          ("TCS", "TATA CONSULTANCY")]);
        with_py(|py| {
            assert_eq!(found(py, &idx, "inf", 12), ["INFIBEAM", "INFY", "NAUKRI"]);
            assert_eq!(found(py, &idx, "  Tata ", 12), ["TCS"]);   // trimmed, case-insensitive, by name
            assert_eq!(found(py, &idx, "inf", 2), ["INFIBEAM", "INFY"]);
            assert!(found(py, &idx, "   ", 12).is_empty());
            assert!(found(py, &idx, "zzz", 12).is_empty());
        });
    }

    #[test]
    fn name_of_is_exact() {
        let idx = index(&[("INFY", "INFOSYS"), ("TCS", "TATA CONSULTANCY")]);
        assert_eq!(idx.name_of("TCS"), "TATA CONSULTANCY");
        assert_eq!(idx.name_of("tcs"), "");
        assert_eq!(idx.name_of("TC"), "");
    }

    #[test]
    fn etfs_are_recognised_by_name_or_ticker_ending() {
        // the words the app uses (ETF_NAME_WORDS / ETF_SYMBOL_ENDS in kitedesktop.py)
        let words = vec![" ETF".to_string(), "ETF ".to_string(), "BEES".to_string()];
        let ends = vec!["BEES".to_string(), "ETF".to_string(), "IETF".to_string(), "-ETF".to_string()];
        let idx = index(&[
            ("NIFTYBEES", "NIPPON INDIA ETF NIFTY BEES"),
            ("SETFNIF50", "SBI-ETF NIFTY 50"),
            ("GOLDIETF", "ICICI PRU GOLD"),
            ("MON100", "MOTILAL OS NASDAQ100 ETF"),
            ("RETFORD", "RETFORD INDUSTRIES"),   // "ETF" inside a word: not an ETF
            ("INFY", "INFOSYS"),
        ]);
        let mut etfs = idx.matching(words, ends);
        etfs.sort();
        assert_eq!(etfs, ["GOLDIETF", "MON100", "NIFTYBEES", "SETFNIF50"]);
    }
}
