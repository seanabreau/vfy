//! Compact collection IDs belong to the authenticated invocation's terminal owner.

use crate::hooks::native_caller::type_slot;
use crate::independent::lifecycle::state::InvocationState;
use crate::results::CollectOnlyCounts;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
use std::rc::{Rc, Weak};

pub(in crate::independent::reporting) fn start(reporter: &Bound<'_, PyAny>) -> PyResult<()> {
    let tty = reporter.call_method0("isatty")?.is_truthy()?;
    let verbose = reporter
        .getattr("config")?
        .getattr("option")?
        .getattr("verbose")?;
    if verbose.ge(i32::from(!tty))? {
        let markup = pyo3::types::PyDict::new(reporter.py());
        markup.set_item("flush", true)?;
        markup.set_item("bold", true)?;
        reporter.call_method("write", ("collecting ... ",), Some(&markup))?;
    }
    Ok(())
}

#[derive(Clone, Copy)]
enum Lines {
    Items,
    NodeIds,
}

fn enabled(invocation: &InvocationState, session: &Bound<'_, PyAny>) -> PyResult<bool> {
    if invocation.is_worker() {
        return Ok(false);
    }
    session
        .getattr("config")?
        .call_method1("getoption", ("collect_only", false))?
        .is_truthy()
}

fn emit(reporter: &Bound<'_, PyAny>, values: &Bound<'_, PyAny>, lines: Lines) -> PyResult<()> {
    if !values.is_truthy()? {
        return Ok(());
    }
    if super::live::verbosity(reporter)?.lt(-1)? {
        let py = reporter.py();
        let counts = pyo3::types::PyDict::new(py);
        for value in values.try_iter()? {
            let value = value?;
            let nodeid = match lines {
                Lines::Items => value.getattr("nodeid")?,
                Lines::NodeIds => value.clone(),
            };
            let path = nodeid.call_method1("split", ("::", 1))?.get_item(0)?;
            let count = match counts.get_item(&path)? {
                Some(count) => count.add(1)?,
                None => 1_i32.into_pyobject(py)?.into_any(),
            };
            counts.set_item(path, count)?;
        }
        let sorted = py
            .import("builtins")?
            .getattr("sorted")?
            .call1((counts.call_method0("items")?,))?;
        for pair in sorted.try_iter()? {
            let pair = pair?;
            let line = reporter.getattr("_tw")?.getattr("line")?;
            let text = pyo3::types::PyString::new(py, "{}: {}")
                .call_method1("format", (pair.get_item(0)?, pair.get_item(1)?))?;
            line.call1((text,))?;
        }
        return Ok(());
    }
    for value in values.try_iter()? {
        let value = value?;
        // Select the live writer before reading the current item's nodeid.
        let result = {
            let line = reporter.getattr("_tw")?.getattr("line")?;
            let text = match lines {
                Lines::Items => value.getattr("nodeid")?,
                Lines::NodeIds => value.clone(),
            };
            line.call1((text,))
        }?;
        drop(result);
    }
    Ok(())
}

/// This resource weakly references the same native authority, never its Session.
#[pyclass(frozen, unsendable, module = "vfy._native._pytest")]
struct NativeCollectionDisplay {
    invocation: Weak<InvocationState>,
}

#[pymethods]
impl NativeCollectionDisplay {
    fn __call__(&self, reporter: &Bound<'_, PyAny>, session: &Bound<'_, PyAny>) -> PyResult<()> {
        let invocation = self.invocation.upgrade().ok_or_else(|| {
            PyRuntimeError::new_err("terminal collection invocation is no longer available")
        })?;
        if invocation.is_worker() {
            return Ok(());
        }
        let kwargs = pyo3::types::PyDict::new(reporter.py());
        kwargs.set_item("final", true)?;
        reporter.call_method("report_collect", (), Some(&kwargs))?;
        let config = reporter.getattr("config")?;
        let hook = config
            .getattr("hook")?
            .getattr("pytest_report_collectionfinish")?;
        let kwargs = pyo3::types::PyDict::new(reporter.py());
        kwargs.set_item("config", config)?;
        kwargs.set_item("start_path", reporter.getattr("startpath")?)?;
        kwargs.set_item("items", session.getattr("items")?)?;
        let results = hook.call((), Some(&kwargs))?;
        super::write_report_lines(reporter, &results)?;
        if enabled(&invocation, session)? {
            emit(reporter, &session.getattr("items")?, Lines::Items)?;
        }
        Ok(())
    }
}

pub(in crate::independent) fn callback(
    py: Python<'_>,
    invocation: &Rc<InvocationState>,
) -> PyResult<Py<PyAny>> {
    Ok(Py::new(
        py,
        NativeCollectionDisplay {
            invocation: Rc::downgrade(invocation),
        },
    )?
    .into_any())
}

pub(in crate::independent) fn collect_only_counts(
    reporter: &Bound<'_, PyAny>,
) -> PyResult<Option<CollectOnlyCounts>> {
    let py = reporter.py();
    let terminal = py.import("vfy.independent.terminal")?;
    let base = terminal.getattr("TerminalReporter")?;
    let reporter_type = reporter.get_type();
    // A replacement can delegate to the default footer. Capture its ordinary
    // buckets without calling a custom formatter or custom stats descriptor.
    if !reporter_type.is(&base)
        && (!reporter_type.is_subclass(&base)?
            || super::native_stats_owner(reporter)?.is_none()
            || type_slot(reporter, pyo3::intern!(py, "_numcollected"))?.is_some())
    {
        return Ok(None);
    }
    if super::super::terminal_stats::verbosity(reporter)?.lt(-1)? {
        if !custom_footer(
            reporter,
            &base,
            &terminal.getattr("_DEFAULT_SUMMARY_STATS")?,
        )? || type_slot(reporter, pyo3::intern!(py, "_numcollected"))?.is_some()
        {
            return Ok(None);
        }
        let Some(count) = quiet_deselected_count(reporter)? else {
            return Ok(None);
        };
        return reporter_counts(reporter, count);
    }
    let deselected = super::super::terminal_stats::reports(
        reporter,
        PyString::new(py, "deselected").as_any(),
        super::super::terminal_stats::ReportFilter::SummaryCounted,
    )?;
    reporter_counts(reporter, deselected.bind(py).len())
}

fn reporter_counts(
    reporter: &Bound<'_, PyAny>,
    deselected: usize,
) -> PyResult<Option<CollectOnlyCounts>> {
    let collected = reporter.getattr("_numcollected")?;
    let Some(collected) = collected
        .cast_exact::<PyInt>()
        .ok()
        .and_then(|value| value.extract::<usize>().ok())
    else {
        return Ok(None);
    };
    Ok(Some(CollectOnlyCounts {
        collected,
        deselected,
    }))
}

fn custom_footer(
    reporter: &Bound<'_, PyAny>,
    base: &Bound<'_, PyAny>,
    default: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let name = pyo3::intern!(reporter.py(), "summary_stats");
    let Some(method) = type_slot(reporter, name)? else {
        return Ok(false);
    };
    if !method.is(default) {
        return Ok(method.is_callable());
    }
    // Use the built-in instance dictionary descriptor. A replacement may define its own.
    let attributes = base
        .getattr("__dict__")?
        .get_item("__dict__")?
        .call_method1("__get__", (reporter, reporter.get_type()))?
        .cast_into_exact::<PyDict>()?;
    Ok(attributes
        .get_item(name)?
        .is_some_and(|value| value.is_callable()))
}

fn quiet_deselected_count(reporter: &Bound<'_, PyAny>) -> PyResult<Option<usize>> {
    let py = reporter.py();
    let Some(index) = super::native_stats_owner(reporter)? else {
        return Ok(None);
    };
    let stats = {
        let index = index.borrow();
        match &index.terminal.buckets {
            Some(super::TerminalBuckets::Public(stats)) => stats.clone_ref(py),
            Some(super::TerminalBuckets::Native { buckets, .. }) => {
                return Ok((!buckets.iter().any(|(key, _)| key == "deselected")).then_some(0));
            }
            None => return Ok(None),
        }
    };
    let Ok(stats) = stats.bind(py).cast_exact::<PyDict>() else {
        return Ok(None);
    };
    if !stats
        .keys()
        .iter()
        .all(|key| key.is_exact_instance_of::<PyString>())
    {
        return Ok(None);
    }
    let Some(rows) = stats.get_item("deselected")? else {
        return Ok(Some(0));
    };
    let Ok(rows) = rows.cast_into_exact::<PyList>() else {
        return Ok(None);
    };
    if rows.is_empty() {
        return Ok(Some(0));
    }

    // An override can delegate to the quiet default. Only inspect ordinary function
    // rows here, without invoking arbitrary count properties on a worker.
    let function = py.import("vfy.independent.protocol")?.getattr("Function")?;
    let first = rows.get_item(0)?;
    let counted = pyo3::intern!(py, "count_towards_summary");
    let getattribute = py
        .import("builtins")?
        .getattr("object")?
        .getattr("__getattribute__")?;
    if !first.get_type().is(&function)
        || type_slot(&first, pyo3::intern!(py, "__getattr__"))?.is_some()
        || type_slot(&first, counted)?.is_some()
        || !type_slot(&first, pyo3::intern!(py, "__getattribute__"))?
            .is_some_and(|method| method.is(&getattribute))
    {
        return Ok(None);
    }
    let mut total = 0;
    for row in rows.iter() {
        if !row.get_type().is(&function) {
            return Ok(None);
        }
        if let Some(value) = row.getattr_opt(counted)? {
            if !value.is_exact_instance_of::<PyBool>() {
                return Ok(None);
            }
            total += usize::from(value.is_truthy()?);
        } else {
            total += 1;
        }
    }
    Ok(Some(total))
}

/// The controller consumes its existing validated result without inventing Items.
pub(in crate::independent) fn result(
    invocation: &InvocationState,
    session: &Bound<'_, PyAny>,
    result: &Bound<'_, crate::results::NativeRunResult>,
) -> PyResult<()> {
    if !enabled(invocation, session)? {
        return Ok(());
    }
    let reporter = session
        .getattr("config")?
        .getattr("pluginmanager")?
        .call_method1("get_plugin", ("terminalreporter",))?;
    if !reporter.is_none() {
        emit(
            &reporter,
            &result.getattr("collection_nodeids")?,
            Lines::NodeIds,
        )?;
    }
    Ok(())
}

#[cfg(test)]
mod tests;
