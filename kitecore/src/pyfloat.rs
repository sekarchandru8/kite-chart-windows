//! Python semantics the ports depend on (float sums and rounding, str()), so
//! results match the old Python code bit for bit.

use pyo3::prelude::*;

/// Python `None if v is None else str(v)` for an optional dict value.
pub fn opt_str(v: Option<Bound<'_, PyAny>>) -> PyResult<Option<String>> {
    match v {
        Some(v) if !v.is_none() => Ok(Some(v.str()?.to_string())),
        _ => Ok(None),
    }
}


/// Python 3.12+ `sum()` over floats: Neumaier compensated summation,
/// starting from 0, compensation added at the end only if it is finite.
pub fn py_sum<I: IntoIterator<Item = f64>>(items: I) -> f64 {
    let mut f = 0.0_f64;
    let mut c = 0.0_f64;
    for x in items {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

/// Python `round(x, ndigits)`: correctly rounded, ties to even on the exact
/// binary value. Rust's `{:.N}` formatting is also exact with ties-to-even.
pub fn py_round(x: f64, ndigits: usize) -> f64 {
    if !x.is_finite() {
        return x;
    }
    format!("{:.*}", ndigits, x).parse().unwrap_or(x)
}

/// Python `round(x)` (to an integer): ties to even.
pub fn py_round0(x: f64) -> f64 {
    x.round_ties_even()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_matches_python() {
        // Python: round(2.675, 2) == 2.67 (binary value is just below), round(0.125, 2) == 0.12
        assert_eq!(py_round(2.675, 2), 2.67);
        assert_eq!(py_round(0.125, 2), 0.12);
        assert_eq!(py_round(0.375, 2), 0.38);
        assert_eq!(py_round(-1.005, 2), -1.0);
        assert!(py_round(f64::NAN, 2).is_nan());
        assert_eq!((py_round0(2.5), py_round0(3.5), py_round0(12.75)), (2.0, 4.0, 13.0));
    }

    #[test]
    fn sum_matches_python() {
        assert_eq!(py_sum([0.1; 10]), 1.0); // plain f64 addition gives 0.9999999999999999
        assert_eq!(py_sum([1e100, 1.0, -1e100]), 1.0);
        assert_eq!(py_sum(std::iter::empty()), 0.0);
    }
}
