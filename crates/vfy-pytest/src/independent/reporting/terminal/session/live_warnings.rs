//! Render the serial reporter's warning rows against its current public state.

use super::{collapsed_warning_locations, warning_footer, warning_header, write_warning_group};
use crate::independent::reporting::{NativeSessionReports, terminal};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

pub(super) fn show(
    reporter: &Bound<'_, PyAny>,
    history: &Bound<'_, NativeSessionReports>,
) -> PyResult<()> {
    let py = reporter.py();
    let all = if let Some(rows) = terminal::native_category_reports(reporter, "warnings")? {
        rows.into_any()
    } else {
        reporter
            .getattr("stats")?
            .call_method1("get", ("warnings",))?
    };
    if !all.is_truthy()? {
        return Ok(());
    }
    let cursor = history.borrow().summary.warning_cursor;
    let rows = if let Some(cursor) = cursor {
        let slice = py.get_type::<PySlice>().call1((cursor, py.None()))?;
        all.get_item(slice)?
    } else {
        all
    };
    let displayed = rows.len()?;
    history.borrow_mut().summary.warning_cursor = Some(displayed);
    if !rows.is_truthy()? {
        return Ok(());
    }
    let groups = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        groups
            .call_method1("setdefault", (row.getattr("message")?, PyList::empty(py)))?
            .call_method1("append", (row,))?;
    }
    let writer = warning_header(reporter, cursor.is_some())?;
    for (message, rows) in &groups {
        let mut locations = Vec::new();
        for row in rows.try_iter()? {
            let location = row?
                .getattr("get_location")?
                .call1((reporter.getattr("config")?,))?;
            if location.is_truthy()? {
                locations.push(location.str()?.to_str()?.to_owned());
            }
        }
        write_warning_group(&writer, &message, &collapsed_warning_locations(locations))?;
    }
    warning_footer(&writer)
}
