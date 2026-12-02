//! Expand Python containers for a line-by-line assertion difference.

use pyo3::prelude::*;

#[pyfunction]
pub(crate) fn independent_iterable_diff(
    left: &Bound<'_, PyAny>,
    right: &Bound<'_, PyAny>,
) -> PyResult<Vec<String>> {
    let py = left.py();
    let printer = py
        .import("vfy.independent.pprint")?
        .getattr("PrettyPrinter")?
        .call0()?;
    let expected = printer
        .call_method1("pformat", (right,))?
        .call_method0("splitlines")?;
    let actual = printer
        .call_method1("pformat", (left,))?
        .call_method0("splitlines")?;
    py.import("difflib")?
        .call_method1("ndiff", (expected, actual))?
        .try_iter()?
        .map(|line| line?.call_method0("rstrip")?.extract())
        .collect()
}
