//! MIS-leverage filter shared by every chart page.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

struct Rule {
    on: bool,
    le: bool,
    want: f64,
}

impl Rule {
    fn from_nse(nse: &Bound<'_, PyDict>) -> PyResult<Self> {
        let on = match nse.get_item("lev_filter")? {
            Some(v) => v.is_truthy()?,
            None => false,
        };
        let le = match nse.get_item("lev_dir")? {
            Some(v) => v.eq("le")?,
            None => false,
        };
        // float(nse.get("lev_value") or 0)
        let want = match nse.get_item("lev_value")? {
            Some(v) if v.is_truthy()? => v.call_method0("__float__").or_else(|_| {
                v.py().import("builtins")?.getattr("float")?.call1((v,))
            })?.extract::<f64>()?,
            _ => 0.0,
        };
        Ok(Rule { on, le, want })
    }

    fn pass(&self, lev: f64) -> bool {
        if self.le {
            lev <= self.want + 1e-9
        } else {
            lev >= self.want - 1e-9
        }
    }
}

/// Keep the first `limit` rows whose symbol has an MIS leverage in `levs`
/// (and, with the filter on, passes it). The row dicts are returned as is.
#[pyfunction]
#[pyo3(signature = (rows, levs, nse, limit=4))]
pub fn lev_filter<'py>(
    py: Python<'py>,
    rows: Vec<Bound<'py, PyDict>>,
    levs: &Bound<'py, PyDict>,
    nse: &Bound<'py, PyDict>,
    limit: usize,
) -> PyResult<Bound<'py, PyList>> {
    let rule = Rule::from_nse(nse)?;
    let out = PyList::empty(py);
    for r in rows {
        if out.len() >= limit {
            break;
        }
        let Some(sym) = r.get_item("symbol")? else { continue };
        let Some(lev) = levs.get_item(&sym)?.filter(|v| !v.is_none()) else { continue };
        if rule.on && !rule.pass(lev.extract::<f64>()?) {
            continue;
        }
        out.append(r)?;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::with_py;

    fn run(on: bool, dir: &str, want: f64, limit: usize) -> Vec<String> {
        with_py(|py| {
            let rows: Vec<Bound<'_, PyDict>> = ["A", "B", "C", "NOLEV", "NONE", "D"].iter().map(|s| {
                let d = PyDict::new(py);
                d.set_item("symbol", *s).unwrap();
                d
            }).collect();
            let levs = PyDict::new(py);
            for (s, l) in [("A", 5.0), ("B", 3.0), ("C", 4.0), ("D", 5.0)] {
                levs.set_item(s, l).unwrap();
            }
            levs.set_item("NONE", py.None()).unwrap();
            let nse = PyDict::new(py);
            nse.set_item("lev_filter", on).unwrap();
            nse.set_item("lev_dir", dir).unwrap();
            nse.set_item("lev_value", want).unwrap();
            lev_filter(py, rows, &levs, &nse, limit).unwrap().iter()
                .map(|r| r.get_item("symbol").unwrap().extract::<String>().unwrap())
                .collect()
        })
    }

    #[test]
    fn stocks_without_mis_leverage_are_skipped() {
        assert_eq!(run(false, "ge", 0.0, 10), ["A", "B", "C", "D"]);
    }

    #[test]
    fn at_least_filter_is_inclusive() {
        assert_eq!(run(true, "ge", 4.0, 10), ["A", "C", "D"]);
    }

    #[test]
    fn at_most_filter_is_inclusive() {
        assert_eq!(run(true, "le", 4.0, 10), ["B", "C"]);
    }

    #[test]
    fn next_stock_moves_up_until_limit() {
        // B fails the filter, so D (5th in the list) fills the third slot
        assert_eq!(run(true, "ge", 4.0, 3), ["A", "C", "D"]);
        assert_eq!(run(true, "ge", 4.0, 2), ["A", "C"]);
    }
}
