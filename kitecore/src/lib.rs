//! kitecore — the Rust half of Kite Chart v5.
//!
//! Python (kitedesktop.py) keeps everything that talks to the outside world:
//! Flask, Kite Connect, the KiteTicker websocket and the pywebview window.
//! Every stock list comes from Zerodha Kite itself (no NSE website). Every pure data-crunching step those layers feed is done
//! here instead:
//!
//!   * Kite lists    Market (quote sweep -> top gainers / losers / most active,
//!                   breadth), fno_underlyings (F&O stock universe)
//!   * leverage      lev_filter
//!   * instruments   build_instruments, SymbolIndex (page-2 search box)
//!   * candles       CandleSeries / CandleStore (chart series, week/month resample,
//!                   shared cache), candles_series_obj (fallback parse)
//!   * P&L           brokerage_report (Zerodha charges on today's trades)
//!   * Kite I/O      kite_candles (raw historical JSON -> chart JSON, no GIL),
//!                   instruments_from_csv (raw instrument CSV, no GIL),
//!                   parse_ticks (KiteTicker binary frames)
//!   * RAM meter     mem_report (process snapshot, no GIL)
//!
//! Each function reproduces the old Python implementation exactly (same
//! ordering, same rounding, same float summation).

use pyo3::prelude::*;

mod brokerage;
mod candles;
mod instruments;
mod kitelists;
mod leverage;
mod procmem;
mod pyfloat;
mod ticks;

/// Tests that call the Python-facing functions run them in an embedded
/// interpreter (`cargo test`, see README).
#[cfg(test)]
pub(crate) fn with_py<R>(f: impl for<'py> FnOnce(Python<'py>) -> R) -> R {
    Python::initialize();
    Python::attach(f)
}

#[pymodule]
fn kitecore(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<kitelists::Market>()?;
    m.add_function(wrap_pyfunction!(kitelists::fno_underlyings, m)?)?;
    m.add_function(wrap_pyfunction!(leverage::lev_filter, m)?)?;
    m.add_function(wrap_pyfunction!(instruments::build_instruments, m)?)?;
    m.add_class::<instruments::SymbolIndex>()?;
    m.add_function(wrap_pyfunction!(candles::candles_series_obj, m)?)?;
    m.add_function(wrap_pyfunction!(candles::kite_candles, m)?)?;
    m.add_class::<candles::CandleSeries>()?;
    m.add_class::<candles::CandleStore>()?;
    m.add_function(wrap_pyfunction!(instruments::instruments_from_csv, m)?)?;
    m.add_function(wrap_pyfunction!(ticks::parse_ticks, m)?)?;
    m.add_function(wrap_pyfunction!(procmem::mem_report, m)?)?;
    m.add_function(wrap_pyfunction!(brokerage::brokerage_report, m)?)?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
