//! KiteTicker binary frames -> tick dicts, replacing kiteconnect's
//! struct.unpack-per-field `_parse_binary` for LTP, index-quote and quote
//! packets. Packets that carry timestamps (index full = 32 bytes, full =
//! 184 bytes) make it return None so the caller falls back to kiteconnect.

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

const CDS: u32 = 3;
const BCD: u32 = 6;
const NCO: u32 = 12;
const INDICES: u32 = 9;

fn u16_at(b: &[u8], i: usize) -> Option<usize> {
    Some(u16::from_be_bytes(b.get(i..i + 2)?.try_into().ok()?) as usize)
}

fn u32_at(p: &[u8], i: usize) -> u32 {
    u32::from_be_bytes(p[i..i + 4].try_into().unwrap())
}

#[pyfunction]
pub fn parse_ticks<'py>(py: Python<'py>, bin: &Bound<'py, PyBytes>) -> PyResult<Option<Bound<'py, PyList>>> {
    let b = bin.as_bytes();
    let out = PyList::empty(py);
    if b.len() < 2 {
        return Ok(Some(out)); // heartbeat
    }
    // Split first, so an unsupported or truncated frame falls back untouched.
    let Some(n) = u16_at(b, 0) else { return Ok(None) };
    let mut packets = Vec::with_capacity(n);
    let mut j = 2;
    for _ in 0..n {
        let Some(len) = u16_at(b, j) else { return Ok(None) };
        let end = (j + 2 + len).min(b.len());
        let p = b.get(j + 2..end).unwrap_or(&[]);
        if matches!(p.len(), 32 | 184) {
            return Ok(None); // carries datetimes: kiteconnect builds those
        }
        packets.push(p);
        j += 2 + len;
    }
    for p in packets {
        if !matches!(p.len(), 8 | 28 | 44) {
            continue; // kiteconnect ignores other lengths too
        }
        let token = u32_at(p, 0);
        let seg = token & 0xff;
        let div = match seg {
            CDS => 10_000_000.0,
            BCD | NCO => 10_000.0,
            _ => 100.0,
        };
        let px = |i: usize| u32_at(p, i) as f64 / div;
        let d = PyDict::new(py);
        d.set_item("tradable", seg != INDICES)?;
        match p.len() {
            8 => {
                d.set_item("mode", "ltp")?;
                d.set_item("instrument_token", token)?;
                d.set_item("last_price", px(4))?;
            }
            28 => {
                let (last, close) = (px(4), px(20));
                d.set_item("mode", "quote")?;
                d.set_item("instrument_token", token)?;
                d.set_item("last_price", last)?;
                let ohlc = PyDict::new(py);
                ohlc.set_item("high", px(8))?;
                ohlc.set_item("low", px(12))?;
                ohlc.set_item("open", px(16))?;
                ohlc.set_item("close", close)?;
                d.set_item("ohlc", ohlc)?;
                set_change(&d, last, close)?;
            }
            _ => {
                let (last, close) = (px(4), px(40));
                d.set_item("mode", "quote")?;
                d.set_item("instrument_token", token)?;
                d.set_item("last_price", last)?;
                d.set_item("last_traded_quantity", u32_at(p, 8))?;
                d.set_item("average_traded_price", px(12))?;
                d.set_item("volume_traded", u32_at(p, 16))?;
                d.set_item("total_buy_quantity", u32_at(p, 20))?;
                d.set_item("total_sell_quantity", u32_at(p, 24))?;
                let ohlc = PyDict::new(py);
                ohlc.set_item("open", px(28))?;
                ohlc.set_item("high", px(32))?;
                ohlc.set_item("low", px(36))?;
                ohlc.set_item("close", close)?;
                d.set_item("ohlc", ohlc)?;
                set_change(&d, last, close)?;
            }
        }
        out.append(d)?;
    }
    Ok(Some(out))
}

fn set_change(d: &Bound<'_, PyDict>, last: f64, close: f64) -> PyResult<()> {
    if close != 0.0 {
        d.set_item("change", (last - close) * 100.0 / close)
    } else {
        d.set_item("change", 0)
    }
}

#[cfg(test)]
mod tests {
    //! Frames built by hand from Kite's WebSocket binary format: a 2-byte
    //! packet count, then per packet a 2-byte length and the packet; all
    //! integers big-endian, prices in paise (÷100) for NSE/BSE/indices.
    use super::*;
    use crate::with_py;

    fn token(id: u32, seg: u32) -> u32 {
        (id << 8) | seg
    }

    fn packet(fields: &[u32]) -> Vec<u8> {
        fields.iter().flat_map(|v| v.to_be_bytes()).collect()
    }

    fn frame(packets: &[Vec<u8>]) -> Vec<u8> {
        let mut b = (packets.len() as u16).to_be_bytes().to_vec();
        for p in packets {
            b.extend((p.len() as u16).to_be_bytes());
            b.extend(p);
        }
        b
    }

    /// parse_ticks on `bytes`: None = "let kiteconnect handle it".
    fn parse(bytes: &[u8], check: impl for<'py> FnOnce(Option<Bound<'py, PyList>>)) {
        with_py(|py| check(parse_ticks(py, &PyBytes::new(py, bytes)).unwrap()));
    }

    fn f(d: &Bound<'_, PyAny>, k: &str) -> f64 {
        d.get_item(k).unwrap().extract().unwrap()
    }

    #[test]
    fn heartbeat_gives_no_ticks() {
        for hb in [&b""[..], &[0u8][..]] {
            parse(hb, |t| assert_eq!(t.unwrap().len(), 0));
        }
    }

    #[test]
    fn ltp_packet() {
        let tok = token(408065, 1); // NSE
        parse(&frame(&[packet(&[tok, 150_050])]), |t| {
            let t = t.unwrap();
            assert_eq!(t.len(), 1);
            let d = t.get_item(0).unwrap();
            assert_eq!(d.get_item("mode").unwrap().extract::<String>().unwrap(), "ltp");
            assert_eq!(d.get_item("instrument_token").unwrap().extract::<u32>().unwrap(), tok);
            assert_eq!(f(&d, "last_price"), 1500.50);
            assert!(d.get_item("tradable").unwrap().extract::<bool>().unwrap());
        });
    }

    #[test]
    fn index_quote_packet_is_not_tradable() {
        // NIFTY: ltp 24,100.00, high 24,200, low 23,900, open 24,000, close 24,000
        let p = packet(&[token(256265, 9), 2_410_000, 2_420_000, 2_390_000, 2_400_000, 2_400_000, 0]);
        parse(&frame(&[p]), |t| {
            let d = t.unwrap().get_item(0).unwrap();
            assert!(!d.get_item("tradable").unwrap().extract::<bool>().unwrap());
            assert_eq!(d.get_item("mode").unwrap().extract::<String>().unwrap(), "quote");
            let o = d.get_item("ohlc").unwrap();
            assert_eq!((f(&o, "high"), f(&o, "low"), f(&o, "open"), f(&o, "close")),
                       (24200.0, 23900.0, 24000.0, 24000.0));
            assert!((f(&d, "change") - 0.416_666_666).abs() < 1e-6); // +100 on 24,000
        });
    }

    #[test]
    fn stock_quote_packet() {
        // ltp 1,010.50, qty 25, avg 1,005.25, vol 1,234,567, buy 5,000, sell 7,000,
        // open 1,000, high 1,020, low 995, close 1,000
        let p = packet(&[token(738561, 1), 101_050, 25, 100_525, 1_234_567, 5_000, 7_000,
                         100_000, 102_000, 99_500, 100_000]);
        parse(&frame(&[p]), |t| {
            let d = t.unwrap().get_item(0).unwrap();
            assert_eq!(f(&d, "last_price"), 1010.50);
            assert_eq!(d.get_item("last_traded_quantity").unwrap().extract::<u32>().unwrap(), 25);
            assert_eq!(f(&d, "average_traded_price"), 1005.25);
            assert_eq!(d.get_item("volume_traded").unwrap().extract::<u32>().unwrap(), 1_234_567);
            assert_eq!(d.get_item("total_buy_quantity").unwrap().extract::<u32>().unwrap(), 5_000);
            assert_eq!(d.get_item("total_sell_quantity").unwrap().extract::<u32>().unwrap(), 7_000);
            let o = d.get_item("ohlc").unwrap();
            assert_eq!((f(&o, "open"), f(&o, "high"), f(&o, "low"), f(&o, "close")),
                       (1000.0, 1020.0, 995.0, 1000.0));
            assert!((f(&d, "change") - 1.05).abs() < 1e-9);
        });
    }

    #[test]
    fn price_divisor_depends_on_segment() {
        let frames = frame(&[
            packet(&[token(1, 3), 835_000_000]),  // CDS (currency): ÷ 1,00,00,000
            packet(&[token(2, 6), 835_000]),      // BCD: ÷ 10,000
            packet(&[token(3, 12), 835_000]),     // NCO: ÷ 10,000
            packet(&[token(4, 2), 8_350]),        // NFO: ÷ 100
        ]);
        parse(&frames, |t| {
            let t = t.unwrap();
            let px: Vec<f64> = (0..4).map(|i| f(&t.get_item(i).unwrap(), "last_price")).collect();
            assert_eq!(px, [83.5, 83.5, 83.5, 83.5]);
        });
    }

    #[test]
    fn zero_close_gives_zero_change() {
        let p = packet(&[token(9, 1), 100, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
        parse(&frame(&[p]), |t| assert_eq!(f(&t.unwrap().get_item(0).unwrap(), "change"), 0.0));
    }

    #[test]
    fn several_packets_and_odd_lengths_skipped() {
        let frames = frame(&[packet(&[token(1, 1), 100]), vec![0u8; 12], packet(&[token(2, 1), 200])]);
        parse(&frames, |t| {
            let t = t.unwrap();
            assert_eq!(t.len(), 2);
            assert_eq!(f(&t.get_item(1).unwrap(), "last_price"), 2.0);
        });
    }

    #[test]
    fn packets_with_timestamps_go_to_kiteconnect() {
        for len in [32, 184] {
            parse(&frame(&[packet(&[token(1, 1), 100]), vec![0u8; len]]), |t| assert!(t.is_none(), "{len}"));
        }
    }

    #[test]
    fn truncated_frame_goes_to_kiteconnect() {
        let mut b = frame(&[packet(&[token(1, 1), 100])]);
        b[1] = 3; // claims 3 packets, holds 1
        parse(&b, |t| assert!(t.is_none()));
    }
}
