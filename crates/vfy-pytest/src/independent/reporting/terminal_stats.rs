//! Native operations over the terminal's mutable Python protocol resources.

use crate::reporting::SUMMARY_TYPE_COLORS;
use pyo3::basic::CompareOp;
use pyo3::exceptions::PyAssertionError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple};

pub(super) fn live_normal_parts(
    reporter: &Bound<'_, PyAny>,
    main_color: &Bound<'_, PyAny>,
    categories: &Bound<'_, PyAny>,
) -> PyResult<Py<PyList>> {
    let py = reporter.py();
    let colors = PyDict::new(py);
    for (category, color) in SUMMARY_TYPE_COLORS {
        colors.set_item(*category, *color)?;
    }
    let default = PyString::new(py, "yellow");
    let inflected = PyTuple::new(py, ["error", "warnings", "test"])?;
    let format = PyString::new(py, "%d %s");
    let parts = PyList::empty(py);
    for category in categories.try_iter()? {
        let category = category?;
        let reports = reporter.call_method1("_get_reports_to_display", (&category,))?;
        if !reports.is_truthy()? {
            continue;
        }
        let count = reports.len()?;
        let color = colors
            .get_item(&category)?
            .unwrap_or_else(|| default.clone().into_any());
        let markup = PyDict::new(py);
        markup.set_item(&color, true)?;
        markup.set_item("bold", color.rich_compare(main_color, CompareOp::Eq)?)?;
        let label = if inflected.contains(&category)? {
            let singular = category.call_method1("replace", ("warnings", "warning"))?;
            if count == 1 {
                singular
            } else {
                singular.add("s")?
            }
        } else {
            category
        };
        parts.append((format.rem((count, label))?, markup))?;
    }
    if parts.is_empty() {
        let markup = PyDict::new(py);
        markup.set_item(default, true)?;
        parts.append(("no tests ran", markup))?;
    }
    Ok(parts.unbind())
}

pub(super) fn live_collect_only_parts(
    reporter: &Bound<'_, PyAny>,
    index: Option<&Bound<'_, super::NativeSessionReports>>,
) -> PyResult<crate::reporting::SummaryStats> {
    let Some(index) = index.filter(|index| index.borrow().terminal.worker_footer.is_some()) else {
        let display = |key| {
            reporter
                .call_method1("_get_reports_to_display", (key,))?
                .len()
        };
        let deselected = display("deselected")?;
        let errors = display("error")?;
        return collect_only_parts(
            reporter.py(),
            || reporter.getattr("_numcollected"),
            deselected,
            errors,
        );
    };
    let deselected_display = reporter.getattr("_get_reports_to_display")?;
    let deselected = deselected_display.call1(("deselected",))?.len()?;
    let error_display = reporter.getattr("_get_reports_to_display")?;
    let errors = error_display.call1(("error",))?.len()?;
    let py = reporter.py();
    if deselected == 0
        && let Some(counts) = super::terminal::worker_footer_counts(index)?
        && default_display_methods(reporter, &deselected_display, &error_display)?
        && super::terminal::native_stats_owner(reporter)?.is_some_and(|owner| owner.is(index))
        && super::terminal::session::is_active_reporter(reporter)?
        && crate::hooks::native_caller::type_slot(reporter, pyo3::intern!(py, "_numcollected"))?
            .is_none()
        && let Ok(collected) = reporter
            .getattr("_numcollected")?
            .cast_into_exact::<PyInt>()
        && collected.as_any().eq(0)?
    {
        // The replacement's final renderer can use worker totals without inventing
        // deselected Items or overwriting controller stats.
        return collect_only_parts(
            py,
            || Ok(counts.collected.into_pyobject(py)?.into_any()),
            counts.deselected,
            errors,
        );
    }
    collect_only_parts(py, || reporter.getattr("_numcollected"), deselected, errors)
}

fn default_display_methods(
    reporter: &Bound<'_, PyAny>,
    deselected: &Bound<'_, PyAny>,
    error: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let py = reporter.py();
    let method_type = py.import("types")?.getattr("MethodType")?;
    let default = py
        .import("vfy.independent.terminal")?
        .getattr("_DEFAULT_REPORTS_TO_DISPLAY")?;
    for method in [deselected, error] {
        if !method.get_type().is(&method_type)
            || !method.getattr("__self__")?.is(reporter)
            || !method.getattr("__func__")?.is(&default)
        {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Format the stock collect-only line with either live or finalized counts.
pub(super) fn collect_only_parts<'py>(
    py: Python<'py>,
    collected: impl Fn() -> PyResult<Bound<'py, PyAny>>,
    deselected: usize,
    errors: usize,
) -> PyResult<crate::reporting::SummaryStats> {
    let (text, color) = if collected()?.eq(0)? {
        ("no tests collected".to_owned(), "yellow")
    } else if deselected == 0 {
        let count = collected()?;
        let label = if count.ne(1)? { "tests" } else { "test" };
        let text = PyString::new(py, "%d %s collected")
            .rem((count, label))?
            .extract()?;
        (text, "green")
    } else if collected()?.eq(deselected)? {
        (
            format!("no tests collected ({deselected} deselected)"),
            "yellow",
        )
    } else {
        let format_number = |value: Bound<'py, PyAny>| -> PyResult<String> {
            PyString::new(py, "{}")
                .call_method1("format", (value,))?
                .extract()
        };
        let selected = format_number(collected()?.sub(deselected)?)?;
        let count = format_number(collected()?)?;
        (
            format!("{selected}/{count} tests collected ({deselected} deselected)"),
            "green",
        )
    };
    let mut parts = vec![(text, color.to_owned(), false)];
    let main_color = if errors == 0 {
        color
    } else {
        let label = if errors == 1 { "error" } else { "errors" };
        parts.push((format!("{errors} {label}"), "red".to_owned(), false));
        "red"
    };
    Ok((parts, main_color.to_owned()))
}

/// Distinct upstream consumers deliberately filter different report attributes.
#[derive(Clone, Copy)]
pub(super) enum ReportFilter {
    DebuggerHidden,
    SummaryCounted,
}

pub(super) fn add_stats(
    reporter: &Bound<'_, PyAny>,
    category: &Bound<'_, PyAny>,
    items: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = reporter.py();
    let new_category = {
        let stats = reporter.getattr(pyo3::intern!(py, "stats"))?;
        !stats.contains(category)?
    };
    {
        // Re-read after membership: that callback may replace the live mapping.
        let bucket = {
            let setdefault = reporter
                .getattr(pyo3::intern!(py, "stats"))?
                .getattr(pyo3::intern!(py, "setdefault"))?;
            setdefault.call1((category, PyList::empty(py)))?
        };
        bucket.call_method1(pyo3::intern!(py, "extend"), (items,))?;
    }
    if new_category {
        reporter.call_method0(pyo3::intern!(py, "_set_main_color"))?;
    }
    Ok(())
}

pub(super) fn reported_progress(reporter: &Bound<'_, PyAny>) -> PyResult<usize> {
    reporter.getattr("_progress_nodeids_reported")?.len()
}

pub(super) fn bucket_count(reporter: &Bound<'_, PyAny>, category: &str) -> PyResult<usize> {
    if let Some(counts) = super::terminal::native_bucket_counts(reporter)? {
        return Ok(counts
            .iter()
            .find_map(|(name, count)| (name == category).then_some(*count))
            .unwrap_or(0));
    }
    let stats = reporter.getattr("stats")?;
    let get = stats.getattr("get")?;
    get.call1((category, PyList::empty(reporter.py())))?.len()
}

pub(super) fn collection_counts(reporter: &Bound<'_, PyAny>) -> PyResult<(usize, usize, usize)> {
    if let Some(counts) = super::terminal::native_bucket_counts(reporter)? {
        let count = |category: &str| {
            counts
                .iter()
                .find_map(|(name, count)| (name == category).then_some(*count))
                .unwrap_or(0)
        };
        return Ok((count("error"), count("skipped"), count("deselected")));
    }
    let stats = reporter.getattr("stats")?;
    let count = |category: &str| {
        let get = stats.getattr("get")?;
        get.call1((category, PyList::empty(reporter.py())))?.len()
    };
    Ok((count("error")?, count("skipped")?, count("deselected")?))
}

pub(super) fn verbosity<'py>(reporter: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    reporter
        .getattr("config")?
        .getattr("option")?
        .getattr("verbose")
}

pub(super) fn is_last_item<'py>(reporter: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if reporter.getattr("_session")?.is_none() {
        return Err(PyAssertionError::new_err(""));
    }
    reporter.getattr("reported_progress")?.rich_compare(
        reporter.getattr("_session")?.getattr("testscollected")?,
        CompareOp::Eq,
    )
}

pub(super) fn determine_main_color(
    reporter: &Bound<'_, PyAny>,
    unknown: &Bound<'_, PyAny>,
) -> PyResult<&'static str> {
    if let Some(counts) = super::terminal::native_bucket_counts(reporter)? {
        let contains = |name: &str| counts.iter().any(|(category, _)| category == name);
        if contains("failed") || contains("error") {
            return Ok("red");
        }
        if contains("warnings") || contains("xpassed") || unknown.is_truthy()? {
            return Ok("yellow");
        }
        return Ok(
            if contains("passed") || !reporter.getattr("_is_last_item")?.is_truthy()? {
                "green"
            } else {
                "yellow"
            },
        );
    }
    let stats = reporter.getattr("stats")?;
    if stats.contains("failed")? || stats.contains("error")? {
        Ok("red")
    } else if stats.contains("warnings")? || stats.contains("xpassed")? || unknown.is_truthy()? {
        Ok("yellow")
    } else if stats.contains("passed")? || !reporter.getattr("_is_last_item")?.is_truthy()? {
        Ok("green")
    } else {
        Ok("yellow")
    }
}

pub(super) fn set_main_color(reporter: &Bound<'_, PyAny>) -> PyResult<()> {
    let py = reporter.py();
    let unknown = PyList::empty(py);
    let names = match super::terminal::native_bucket_counts(reporter)? {
        Some(counts) => PyList::new(py, counts.into_iter().map(|(name, _)| name))?.into_any(),
        None => reporter.getattr("stats")?,
    };
    for found in names.try_iter()? {
        let found = found?;
        if found.is_truthy()?
            && !py
                .import("vfy.independent.terminal")?
                .getattr("KNOWN_TYPES")?
                .contains(&found)?
            && !unknown.contains(&found)?
        {
            unknown.append(found)?;
        }
    }
    let known = py.get_type::<PyList>().call1((py
        .import("vfy.independent.terminal")?
        .getattr("KNOWN_TYPES")?,))?;
    reporter.setattr("_known_types", known.call_method1("__add__", (&unknown,))?)?;
    let determine = reporter.getattr("_determine_main_color")?;
    reporter.setattr("_main_color", determine.call1((unknown.is_truthy()?,))?)?;
    Ok(())
}

pub(super) fn reports(
    reporter: &Bound<'_, PyAny>,
    category: &Bound<'_, PyAny>,
    filter: ReportFilter,
) -> PyResult<Py<PyList>> {
    let py = reporter.py();
    let native = if category.is_exact_instance_of::<PyString>() {
        super::terminal::native_category_reports(reporter, category.cast::<PyString>()?.to_str()?)?
    } else {
        None
    };
    let reports = if let Some(reports) = native {
        reports.into_any()
    } else {
        let get = reporter.getattr("stats")?.getattr("get")?;
        match filter {
            ReportFilter::DebuggerHidden => get.call1((category, PyTuple::empty(py)))?,
            ReportFilter::SummaryCounted => get.call1((category, PyList::empty(py)))?,
        }
    };
    let iterator = reports.try_iter()?;
    let result = PyList::empty(py);
    for report in iterator {
        let report = report?;
        let include = match filter {
            ReportFilter::DebuggerHidden => !report.hasattr("_pdbshown")?,
            ReportFilter::SummaryCounted => py
                .import("builtins")?
                .getattr("getattr")?
                .call1((&report, "count_towards_summary", true))?
                .is_truthy()?,
        };
        if include {
            result.append(report)?;
        }
    }
    Ok(result.unbind())
}
