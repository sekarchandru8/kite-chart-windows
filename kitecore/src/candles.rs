//! Kite historical bars -> lightweight-charts series, with week/month
//! resampling of day bars (Kite has no native week/month interval).
//!
//! Fast path (`kite_candles`): the raw HTTP body of Kite's historical-data
//! call is parsed here and turned straight into the chart's JSON, without the
//! GIL and without kiteconnect's per-bar `dateutil.parser.parse` (which was
//! ~40 µs per bar, i.e. ~77 ms for a 5-day 1-minute chart).

use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use serde::de::{self, Deserializer, IgnoredAny, SeqAccess, Visitor};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fmt;

/// Serialises as the chart's bar: {"time", "open", "high", "low", "close", "volume"}.
#[derive(Clone, Copy, Serialize)]
pub struct Bar {
    time: i64,
    #[serde(skip)]
    ymd: (i32, u32, u32), // calendar date in the bar's own timezone (IST)
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    volume: f64,
}

#[derive(Clone, Copy, PartialEq)]
enum Rule {
    None,
    Week,
    Month,
}

fn rule_of(rule: Option<&str>) -> PyResult<Rule> {
    match rule {
        None => Ok(Rule::None),
        Some("week") => Ok(Rule::Week),
        Some("month") => Ok(Rule::Month),
        Some(other) => Err(PyValueError::new_err(format!("unknown resample rule {other}"))),
    }
}

/// Bucket bars by ISO week or calendar month, labelled with the bucket's
/// first bar; buckets keep first-seen order (as the Python dict did).
fn resample(bars: Vec<Bar>, rule: Rule) -> Result<Vec<Bar>, String> {
    if rule == Rule::None {
        return Ok(bars);
    }
    let mut out: Vec<Bar> = Vec::new();
    let mut slot: HashMap<(i32, u32), usize> = HashMap::new();
    for bar in bars {
        let (y, m, d) = bar.ymd;
        let key = if rule == Rule::Week {
            iso_week(y, m, d).ok_or("bad date")?
        } else {
            (y, m)
        };
        if let Some(&i) = slot.get(&key) {
            let b = &mut out[i];
            if bar.high > b.high {
                b.high = bar.high;
            }
            if bar.low < b.low {
                b.low = bar.low;
            }
            b.close = bar.close;
            b.volume += bar.volume;
        } else {
            slot.insert(key, out.len());
            out.push(bar);
        }
    }
    Ok(out)
}

fn field(r: &Bound<'_, PyDict>, k: &str) -> PyResult<f64> {
    r.get_item(k)?.ok_or_else(|| PyKeyError::new_err(k.to_string()))?.extract()
}

fn bars_from_py(raw: &[Bound<'_, PyDict>]) -> PyResult<Vec<Bar>> {
    raw.iter()
        .map(|r| {
            let d = r.get_item("date")?.ok_or_else(|| PyKeyError::new_err("date"))?;
            let ts: f64 = d.call_method0("timestamp")?.extract()?;
            Ok(Bar {
                time: ts as i64, // int(ts): truncation
                ymd: (d.getattr("year")?.extract()?, d.getattr("month")?.extract()?, d.getattr("day")?.extract()?),
                open: field(r, "open")?,
                high: field(r, "high")?,
                low: field(r, "low")?,
                close: field(r, "close")?,
                volume: field(r, "volume")?,
            })
        })
        .collect()
}

fn bars_to_json(bars: &[Bar]) -> String {
    serde_json::to_string(bars).unwrap_or_else(|_| "[]".into())
}

/// A finished chart series: the JSON text the browser gets, plus the bits the
/// Python route needs. Built without touching Python objects.
#[pyclass(frozen)]
pub struct CandleSeries {
    bars: Vec<Bar>,
    json: String,
}

impl CandleSeries {
    fn new(bars: Vec<Bar>) -> Self {
        let json = bars_to_json(&bars);
        CandleSeries { bars, json }
    }
}

#[pymethods]
impl CandleSeries {
    /// The series as a JSON array: [{"time", "open", "high", "low", "close", "volume"}, ...]
    #[getter]
    fn json(&self) -> &str {
        &self.json
    }

    /// Close of the newest bar, or None for an empty series.
    #[getter]
    fn last_close(&self) -> Option<f64> {
        self.bars.last().map(|b| b.close)
    }
}

/// Fallback path for a reply kite_candles could not parse: `raw` is Kite's
/// chronological [{date, open, high, low, close, volume}] with `date` a
/// datetime (kiteconnect's parse). `rule`: None, "week" (ISO week) or "month".
#[pyfunction]
#[pyo3(signature = (raw, rule=None))]
pub fn candles_series_obj(raw: Vec<Bound<'_, PyDict>>, rule: Option<&str>) -> PyResult<CandleSeries> {
    let rule = rule_of(rule)?;
    let bars = resample(bars_from_py(&raw)?, rule).map_err(PyValueError::new_err)?;
    Ok(CandleSeries::new(bars))
}

// ---- raw Kite JSON -----------------------------------------------------------

/// One Kite candle: ["2026-11-02T09:15:00+0530", o, h, l, c, v (, oi)].
struct RawCandle {
    ts: String,
    ohlcv: [f64; 5],
}

impl<'de> Deserialize<'de> for RawCandle {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = RawCandle;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("a Kite candle array")
            }
            fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<RawCandle, A::Error> {
                let ts: String = seq.next_element()?.ok_or_else(|| de::Error::invalid_length(0, &self))?;
                let mut ohlcv = [0.0; 5];
                for (i, slot) in ohlcv.iter_mut().enumerate() {
                    *slot = seq.next_element()?.ok_or_else(|| de::Error::invalid_length(i + 1, &self))?;
                }
                while seq.next_element::<IgnoredAny>()?.is_some() {} // oi, if present
                Ok(RawCandle { ts, ohlcv })
            }
        }
        d.deserialize_seq(V)
    }
}

#[derive(Deserialize)]
struct HistData {
    candles: Vec<RawCandle>,
}

#[derive(Deserialize)]
struct HistResp {
    status: Option<String>,
    data: Option<HistData>,
}

// ---- calendar maths ------------------------------------------------------------
// Only two things are needed: Kite's timestamps -> epoch seconds + their own
// date, and a date's ISO week. Gregorian calendar, as Python's datetime uses;
// the tests check both against Python's datetime.

/// Days since 1970-01-01 of a calendar date (H. Hinnant's days_from_civil).
fn days_from_civil(y: i32, m: u32, d: u32) -> i64 {
    let y = i64::from(y) - i64::from(m <= 2);
    let era = y.div_euclid(400);
    let yoe = y - era * 400; // 0..=399
    let m = i64::from(m);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + i64::from(d) - 1; // 0..=365
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy; // 0..=146096
    era * 146_097 + doe - 719_468
}

/// The calendar year of a day number (the year part of civil_from_days).
fn year_of_days(z: i64) -> i32 {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153; // March-based month, 0..=11
    (yoe + era * 400 + i64::from(mp >= 10)) as i32
}

fn days_in_month(y: i32, m: u32) -> u32 {
    match m {
        4 | 6 | 9 | 11 => 30,
        2 if (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 => 29,
        2 => 28,
        _ => 31,
    }
}

fn valid_date(y: i32, m: u32, d: u32) -> bool {
    (1..=9999).contains(&y) && (1..=12).contains(&m) && d >= 1 && d <= days_in_month(y, m)
}

/// (ISO year, ISO week) of a date: a Monday-Sunday week belongs to the year
/// its Thursday falls in. None for an impossible date.
fn iso_week(y: i32, m: u32, d: u32) -> Option<(i32, u32)> {
    if !valid_date(y, m, d) {
        return None;
    }
    let days = days_from_civil(y, m, d);
    let from_monday = (days + 3).rem_euclid(7); // 1970-01-01 was a Thursday
    let thursday = days - from_monday + 3;
    let iso_year = year_of_days(thursday);
    Some((iso_year, ((thursday - days_from_civil(iso_year, 1, 1)) / 7 + 1) as u32))
}

/// All-digit, non-empty bytes -> their number.
fn digits(b: &[u8]) -> Option<u32> {
    if b.is_empty() || b.len() > 4 || !b.iter().all(u8::is_ascii_digit) {
        return None;
    }
    Some(b.iter().fold(0, |n, c| n * 10 + u32::from(c - b'0')))
}

/// Kite's timestamp, "2026-11-02T09:15:00+0530" (also accepted: "+05:30",
/// "Z", fractional seconds, which are dropped) -> (epoch seconds, the date
/// in the timestamp's own timezone, i.e. IST).
fn parse_kite_ts(s: &str) -> Result<(i64, (i32, u32, u32)), String> {
    parse_ts(s.as_bytes()).ok_or_else(|| format!("bad Kite timestamp {s:?}"))
}

fn parse_ts(b: &[u8]) -> Option<(i64, (i32, u32, u32))> {
    let num = |i: usize, n: usize| b.get(i..i + n).and_then(digits);
    if b.len() < 20 || b[4] != b'-' || b[7] != b'-' || !matches!(b[10], b'T' | b't' | b' ')
        || b[13] != b':' || b[16] != b':'
    {
        return None;
    }
    let (y, mo, d) = (num(0, 4)? as i32, num(5, 2)?, num(8, 2)?);
    let (h, mi, sec) = (num(11, 2)?, num(14, 2)?, num(17, 2)?);
    if !valid_date(y, mo, d) || h > 23 || mi > 59 || sec > 59 {
        return None;
    }
    let mut zone = &b[19..];
    if let [b'.', frac @ ..] = zone {
        let n = frac.iter().take_while(|c| c.is_ascii_digit()).count();
        if n == 0 {
            return None;
        }
        zone = &frac[n..];
    }
    let offset = match zone {
        [b'Z' | b'z'] => 0,
        [sign @ (b'+' | b'-'), oh1, oh2, rest @ ..] => {
            let mins = match rest {
                [m1, m2] | [b':', m1, m2] => digits(&[*m1, *m2])?,
                _ => return None,
            };
            let hours = digits(&[*oh1, *oh2])?;
            if hours > 23 || mins > 59 {
                return None;
            }
            let secs = i64::from(hours * 3600 + mins * 60);
            if *sign == b'-' { -secs } else { secs }
        }
        _ => return None,
    };
    let local = days_from_civil(y, mo, d) * 86_400 + i64::from(h * 3600 + mi * 60 + sec);
    Some((local - offset, (y, mo, d)))
}

fn parse_hist(body: &[u8], rule: Rule) -> Result<Vec<Bar>, String> {
    let resp: HistResp = serde_json::from_slice(body).map_err(|e| e.to_string())?;
    if resp.status.as_deref() != Some("success") {
        return Err("Kite returned an error".into());
    }
    let candles = resp.data.ok_or("no data")?.candles;
    let mut bars = Vec::with_capacity(candles.len());
    for c in candles {
        let (time, ymd) = parse_kite_ts(&c.ts)?;
        let [open, high, low, close, volume] = c.ohlcv;
        bars.push(Bar { time, ymd, open, high, low, close, volume });
    }
    resample(bars, rule)
}

/// Raw body of Kite's /instruments/historical call -> CandleSeries.
/// Raises ValueError if the body is not a successful Kite candle payload
/// (the caller then lets kiteconnect parse it and raise the proper error).
#[pyfunction]
#[pyo3(signature = (body, rule=None))]
pub fn kite_candles(py: Python<'_>, body: &Bound<'_, PyBytes>, rule: Option<&str>) -> PyResult<CandleSeries> {
    let rule = rule_of(rule)?;
    let bytes = body.as_bytes();
    py.detach(|| parse_hist(bytes, rule).map(CandleSeries::new))
        .map_err(PyValueError::new_err)
}

// ---- server-side candle cache ------------------------------------------------

struct Entry {
    bars: Vec<Bar>,
    from: i64,  // earliest bar start this entry is complete from
    full: bool, // holds the interval's whole lookback (a full chart load)
    at: f64,         // epoch seconds of the last Kite fetch merged in (freshness)
    fetched_at: f64, // when that fetch was sent: its bars are at least this new
}

/// Candles already fetched from Kite, per "SYMBOL|interval". Lets charts that
/// show the same stock (page 1 and page 3, popouts, stock tabs) share one
/// download, and lets live refreshes fetch only the bars since the last one.
#[pyclass(frozen)]
pub struct CandleStore {
    map: std::sync::Mutex<HashMap<String, Entry>>,
}

#[pymethods]
impl CandleStore {
    #[new]
    fn new() -> Self {
        CandleStore { map: std::sync::Mutex::new(HashMap::new()) }
    }

    /// Bars fetched within `max_age` s: all of them (`since` None, needs a
    /// full entry) or those starting at/after `since` (entry must reach back
    /// that far). None = not cached, fetch from Kite.
    /// Returns (series, epoch seconds of the Kite fetch it came from).
    #[pyo3(signature = (key, since, now, max_age))]
    fn get(&self, key: &str, since: Option<i64>, now: f64, max_age: f64) -> Option<(CandleSeries, f64)> {
        let map = self.map.lock().ok()?;
        let e = map.get(key)?;
        if now - e.at > max_age || e.bars.is_empty() {
            return None;
        }
        let series = match since {
            None if e.full => CandleSeries::new(e.bars.clone()),
            None => return None,
            Some(s) if e.from <= s => {
                let i = e.bars.partition_point(|b| b.time < s);
                CandleSeries::new(e.bars[i..].to_vec())
            }
            Some(_) => return None,
        };
        Some((series, e.fetched_at))
    }

    /// Record a Kite fetch covering [from, now]. A full fetch replaces the
    /// entry; a partial one is merged onto an entry that was fetched up to at
    /// least `from` (bars from `from` on are replaced), otherwise it starts a
    /// new partial entry. Entries unused for 15 minutes are dropped.
    /// `sent`: when the Kite request was sent (the bars are at least that new).
    #[pyo3(signature = (key, series, from_, full, now, sent))]
    fn put(&self, key: &str, series: &CandleSeries, from_: i64, full: bool, now: f64, sent: f64) {
        let Ok(mut map) = self.map.lock() else { return };
        map.retain(|_, e| now - e.at < 900.0);
        if series.bars.is_empty() {
            return; // nothing new: keep what we have
        }
        let merged = match map.get_mut(key) {
            Some(e) if !full && e.at >= from_ as f64 && e.from <= from_ => {
                let i = e.bars.partition_point(|b| b.time < from_);
                e.bars.truncate(i);
                e.bars.extend_from_slice(&series.bars);
                e.at = now;
                e.fetched_at = sent;
                true
            }
            _ => false,
        };
        if !merged {
            map.insert(key.to_string(), Entry { bars: series.bars.clone(), from: from_, full, at: now, fetched_at: sent });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A Kite historical-data reply from (timestamp, o, h, l, c, v) rows.
    fn hist(rows: &[(&str, f64, f64, f64, f64, f64)]) -> Vec<u8> {
        let candles: Vec<serde_json::Value> =
            rows.iter().map(|&(t, o, h, l, c, v)| serde_json::json!([t, o, h, l, c, v])).collect();
        serde_json::to_vec(&serde_json::json!({"status": "success", "data": {"candles": candles}})).unwrap()
    }

    /// A day bar at 00:00 IST, as Kite sends them.
    fn day(ymd: &str, o: f64, h: f64, l: f64, c: f64, v: f64) -> (String, f64, f64, f64, f64, f64) {
        (format!("{ymd}T00:00:00+0530"), o, h, l, c, v)
    }

    fn days(rows: &[(String, f64, f64, f64, f64, f64)], rule: Rule) -> Vec<Bar> {
        let r: Vec<_> = rows.iter().map(|(t, o, h, l, c, v)| (t.as_str(), *o, *h, *l, *c, *v)).collect();
        parse_hist(&hist(&r), rule).unwrap()
    }

    fn bar(time: i64, close: f64) -> Bar {
        Bar { time, ymd: (2026, 12, 21), open: close, high: close, low: close, close, volume: 1.0 }
    }

    fn times(s: &CandleSeries) -> Vec<i64> {
        s.bars.iter().map(|b| b.time).collect()
    }

    // ---- parsing Kite's reply -------------------------------------------------

    #[test]
    fn parses_ist_timestamps_to_utc_epoch() {
        let body = hist(&[("2026-11-02T09:15:00+0530", 100.0, 101.0, 99.5, 100.5, 1200.0)]);
        let bars = parse_hist(&body, Rule::None).unwrap();
        assert_eq!(bars.len(), 1);
        assert_eq!(bars[0].time, 1_793_591_100); // 2026-11-02 03:45:00 UTC
        assert_eq!((bars[0].open, bars[0].high, bars[0].low, bars[0].close, bars[0].volume),
                   (100.0, 101.0, 99.5, 100.5, 1200.0));
        assert_eq!(bars[0].ymd, (2026, 11, 2));
    }

    #[test]
    fn ignores_open_interest_column() {
        let body = br#"{"status":"success","data":{"candles":[["2026-11-02T09:15:00+0530",1,2,0.5,1.5,10,777]]}}"#;
        let bars = parse_hist(body, Rule::None).unwrap();
        assert_eq!((bars[0].close, bars[0].volume), (1.5, 10.0));
    }

    #[test]
    fn rejects_error_replies_and_bad_data() {
        assert!(parse_hist(br#"{"status":"error","message":"Invalid token"}"#, Rule::None).is_err());
        assert!(parse_hist(br#"{"status":"success","data":{"candles":[["not a date",1,2,3,4,5]]}}"#, Rule::None).is_err());
        assert!(parse_hist(br#"{"status":"success","data":{"candles":[["2026-11-02T09:15:00+0530",1,2]]}}"#, Rule::None).is_err());
        assert!(parse_hist(b"gateway timeout", Rule::None).is_err());
    }

    #[test]
    fn json_output_has_the_chart_fields() {
        let s = CandleSeries::new(parse_hist(&hist(&[("2026-11-02T09:15:00+0530", 1.0, 2.0, 0.5, 1.5, 10.0)]), Rule::None).unwrap());
        assert_eq!(s.json, r#"[{"time":1793591100,"open":1.0,"high":2.0,"low":0.5,"close":1.5,"volume":10.0}]"#);
        assert_eq!(s.last_close(), Some(1.5));
        assert_eq!(CandleSeries::new(vec![]).last_close(), None);
    }

    // ---- calendar maths, checked against Python's datetime ---------------------

    #[test]
    fn dates_and_iso_weeks_match_python_for_every_day_1900_to_2100() {
        let want: Vec<(i32, u32, u32, i64, i32, u32)> = crate::with_py(|py| {
            let code = c"from datetime import date, timedelta\n\
                         d0, epoch = date(1900, 1, 1), date(1970, 1, 1)\n\
                         rows = [(d.year, d.month, d.day, (d - epoch).days, *d.isocalendar()[:2])\n\
                                 for d in (d0 + timedelta(n) for n in range((date(2100, 12, 31) - d0).days + 1))]";
            let g = pyo3::types::PyDict::new(py);
            py.run(code, Some(&g), None).unwrap();
            g.get_item("rows").unwrap().unwrap().extract().unwrap()
        });
        assert_eq!(want.len(), 73_414);
        for &(y, m, d, days, iy, iw) in &want {
            assert_eq!(days_from_civil(y, m, d), days, "{y}-{m}-{d}");
            assert_eq!(iso_week(y, m, d), Some((iy, iw)), "{y}-{m}-{d}");
        }
    }

    #[test]
    fn timestamps_match_python_in_every_format_kite_might_send() {
        let cases: Vec<(String, i64, i32, u32, u32)> = crate::with_py(|py| {
            let code = c"import random\n\
                         from datetime import datetime, timedelta, timezone\n\
                         rnd, rows = random.Random(7), []\n\
                         for i in range(5000):\n\
                         \x20   off = timedelta(minutes=rnd.choice([330, 0, -300, 345, 60, -570, 840]))\n\
                         \x20   t = datetime(1990, 1, 1, tzinfo=timezone(off)) + timedelta(seconds=rnd.randrange(60 * 365 * 86400))\n\
                         \x20   h, m = divmod(abs(int(off.total_seconds())) // 60, 60)\n\
                         \x20   sign = '-' if off < timedelta(0) else '+'\n\
                         \x20   zone = [f'{sign}{h:02}{m:02}', f'{sign}{h:02}:{m:02}', 'Z' if not off else f'{sign}{h:02}{m:02}'][i % 3]\n\
                         \x20   frac = '.123456' if i % 7 == 0 else ''\n\
                         \x20   rows.append((t.strftime('%Y-%m-%dT%H:%M:%S') + frac + zone, int(t.timestamp()), t.year, t.month, t.day))";
            let g = pyo3::types::PyDict::new(py);
            py.run(code, Some(&g), None).unwrap();
            g.get_item("rows").unwrap().unwrap().extract().unwrap()
        });
        for (ts, epoch, y, m, d) in &cases {
            assert_eq!(parse_kite_ts(ts), Ok((*epoch, (*y, *m, *d))), "{ts}");
        }
    }

    #[test]
    fn impossible_timestamps_are_rejected() {
        for ts in ["2026-02-29T09:15:00+0530", "1900-02-29T09:15:00+0530", "2100-02-29T09:15:00+0530", "2026-13-01T09:15:00+0530", "2026-04-31T09:15:00+0530",
                   "2026-11-02T24:00:00+0530", "2026-11-02T09:60:00+0530", "2026-11-02T09:15:60+0530",
                   "2026-11-02T09:15:00", "2026-11-02T09:15:00+05", "2026-11-02T09:15:00+2400",
                   "2026-11-02T09:15:00.+0530", "2026-11-02 09:15:00 +0530", "2026-1-02T09:15:00+0530",
                   "+026-11-02T09:15:00+0530", "2026-11-02T09:15:00+0530x", "", "not a date", "2026-11-02T09:15:00+0५30"] {
            assert!(parse_kite_ts(ts).is_err(), "{ts}");
        }
        assert_eq!(parse_kite_ts("2028-02-29T00:00:00+0530").unwrap().1, (2028, 2, 29)); // leap days
        assert_eq!(parse_kite_ts("2000-02-29T00:00:00+0530").unwrap().1, (2000, 2, 29)); // every 400 years
        assert_eq!(iso_week(2026, 2, 30), None);
    }

    // ---- week / month resampling ----------------------------------------------

    #[test]
    fn week_bars_combine_ohlcv_and_take_the_first_bars_time() {
        let bars = days(&[
            day("2026-12-14", 100.0, 105.0, 98.0, 104.0, 10.0), // Mon
            day("2026-12-16", 104.0, 110.0, 103.0, 108.0, 20.0), // Wed
            day("2026-12-18", 108.0, 109.0, 95.0, 97.0, 30.0),   // Fri
            day("2026-12-21", 97.0, 99.0, 96.0, 98.0, 5.0),      // next Mon
        ], Rule::Week);
        assert_eq!(bars.len(), 2);
        let w = bars[0];
        assert_eq!((w.open, w.high, w.low, w.close, w.volume), (100.0, 110.0, 95.0, 97.0, 60.0));
        assert_eq!(w.ymd, (2026, 12, 14));
        assert_eq!(bars[1].volume, 5.0);
    }

    #[test]
    fn iso_week_spans_new_year() {
        // Thu 2026-12-31 and Fri 2027-01-01 are both ISO week 2026-W53; Mon 2027-01-04 starts W1.
        let bars = days(&[
            day("2026-12-31", 1.0, 1.0, 1.0, 1.0, 1.0),
            day("2027-01-01", 2.0, 2.0, 2.0, 2.0, 1.0),
            day("2027-01-04", 3.0, 3.0, 3.0, 3.0, 1.0),
        ], Rule::Week);
        assert_eq!(bars.iter().map(|b| b.volume).collect::<Vec<_>>(), [2.0, 1.0]);
    }

    #[test]
    fn month_uses_the_ist_date_not_utc() {
        // Kite's day bar for 1 Dec is 00:00 IST = 30 Nov 18:30 UTC: it must
        // land in December, not November.
        let bars = days(&[
            day("2026-11-30", 10.0, 12.0, 9.0, 11.0, 100.0),
            day("2026-12-01", 11.0, 15.0, 10.0, 14.0, 200.0),
            day("2026-12-02", 14.0, 14.5, 8.0, 9.0, 300.0),
        ], Rule::Month);
        assert_eq!(bars.len(), 2);
        assert_eq!(bars[0].time, 1_795_977_000); // 30 Nov 00:00 IST
        assert_eq!((bars[0].close, bars[0].volume), (11.0, 100.0));
        assert_eq!(bars[1].time, 1_796_063_400); // 1 Dec 00:00 IST
        assert_eq!((bars[1].open, bars[1].high, bars[1].low, bars[1].close, bars[1].volume),
                   (11.0, 15.0, 8.0, 9.0, 500.0));
    }

    #[test]
    fn unknown_resample_rule_is_an_error() {
        assert!(rule_of(Some("year")).is_err());
        assert!(rule_of(Some("week")).is_ok());
        assert!(rule_of(None).is_ok());
    }

    // ---- shared candle cache --------------------------------------------------

    #[test]
    fn cache_serves_full_loads_and_tails() {
        let store = CandleStore::new();
        let s = CandleSeries::new(vec![bar(100, 1.0), bar(160, 2.0), bar(220, 3.0)]);
        store.put("ABC|minute", &s, 100, true, 1000.0, 999.0);

        let (all, fetched) = store.get("ABC|minute", None, 1005.0, 12.0).unwrap();
        assert_eq!((times(&all), fetched), (vec![100, 160, 220], 999.0));
        let (tail, _) = store.get("ABC|minute", Some(160), 1005.0, 12.0).unwrap();
        assert_eq!(times(&tail), [160, 220]);
        assert!(store.get("ABC|minute", Some(50), 1005.0, 12.0).is_none(), "doesn't reach back that far");
        assert!(store.get("ABC|minute", None, 1013.0, 12.0).is_none(), "older than max_age");
        assert!(store.get("XYZ|minute", None, 1005.0, 12.0).is_none());
    }

    #[test]
    fn partial_fetch_replaces_bars_from_its_start() {
        let store = CandleStore::new();
        store.put("K", &CandleSeries::new(vec![bar(100, 1.0), bar(160, 2.0), bar(220, 3.0)]), 100, true, 1000.0, 1000.0);
        // live refresh from t=160: the 160 bar is updated, 280 is new
        store.put("K", &CandleSeries::new(vec![bar(160, 2.5), bar(280, 4.0)]), 160, false, 1010.0, 1009.0);
        let (s, fetched) = store.get("K", None, 1011.0, 12.0).unwrap();
        assert_eq!(times(&s), [100, 160, 280]);
        assert_eq!(s.bars[1].close, 2.5);
        assert_eq!(fetched, 1009.0);
    }

    #[test]
    fn partial_only_entry_is_not_a_full_chart() {
        let store = CandleStore::new();
        store.put("K", &CandleSeries::new(vec![bar(500, 1.0)]), 500, false, 1000.0, 1000.0);
        assert!(store.get("K", None, 1001.0, 12.0).is_none());
        assert!(store.get("K", Some(500), 1001.0, 12.0).is_some());
    }

    #[test]
    fn empty_fetch_keeps_cache_and_idle_entries_expire() {
        let store = CandleStore::new();
        store.put("OLD", &CandleSeries::new(vec![bar(1, 1.0)]), 1, true, 0.0, 0.0);
        store.put("OLD", &CandleSeries::new(vec![]), 1, true, 5.0, 5.0);
        assert!(store.get("OLD", None, 5.0, 12.0).is_some(), "an empty reply doesn't wipe the cache");
        // 15 minutes later any put drops it
        store.put("NEW", &CandleSeries::new(vec![bar(2, 1.0)]), 2, true, 901.0, 901.0);
        assert!(store.get("OLD", None, 901.0, 1e9).is_none());
    }
}
