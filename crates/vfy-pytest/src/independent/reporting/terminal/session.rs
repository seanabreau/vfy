//! Publish session results to the terminal.

use super::super::NativeSessionReports;
use crate::independent::capture::NativeWarningRecorder;
use crate::results::NativeRunResult;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyWeakrefMethods, PyWeakrefReference};
use pyo3::{PyTraverseError, PyVisit};
use vfy_core::test_execution::WarningRecord;

mod live_warnings;

#[derive(Clone, Copy)]
pub(in crate::independent) enum SummaryOrigin {
    Serial,
    WorkerMerge { warning_split: usize },
}

#[derive(Clone, Copy)]
enum WorkerWarningPhase {
    Execution,
    Finish,
}

struct ControllerWarnings<'a> {
    before: &'a [WarningRecord],
    finish: &'a [WarningRecord],
    terminal: &'a [WarningRecord],
}

enum Binding {
    Unbound,
    Active {
        result: Py<NativeRunResult>,
        origin: SummaryOrigin,
    },
    Closed,
}

#[derive(Clone, Copy, Eq, PartialEq)]
enum Projection {
    Pending,
    Consumed,
}

pub(in crate::independent) struct SummarySession {
    binding: Binding,
    projection: Projection,
    terminal_warning_start: Option<usize>,
    warnings: Option<Py<NativeWarningRecorder>>,
}

impl SummarySession {
    pub(in crate::independent::reporting) fn is_publication_owner(&self) -> bool {
        matches!(self.binding, Binding::Active { .. })
    }

    pub(in crate::independent::reporting) fn new() -> Self {
        Self {
            binding: Binding::Unbound,
            projection: Projection::Pending,
            terminal_warning_start: None,
            warnings: None,
        }
    }

    pub(in crate::independent) fn attach_warnings(
        &mut self,
        py: Python<'_>,
        warnings: &Py<NativeWarningRecorder>,
    ) -> PyResult<()> {
        if self.warnings.is_some() {
            return Err(PyRuntimeError::new_err(
                "terminal warning recorder is already attached",
            ));
        }
        self.warnings = Some(warnings.clone_ref(py));
        Ok(())
    }

    pub(in crate::independent) fn project_warnings(
        &self,
        result: &NativeRunResult,
        warnings: &[WarningRecord],
        split: usize,
    ) -> PyResult<Vec<WarningRecord>> {
        let controller = self.warning_phases(warnings, split)?;
        let mut records = result.merged_worker_warnings(controller.before, controller.finish);
        // Controller terminal hooks run after the workers' completed session projection.
        // Their warnings are new occurrences even when the worker emitted the same row.
        records.extend_from_slice(controller.terminal);
        Ok(records)
    }

    fn warning_phases<'a>(
        &self,
        warnings: &'a [WarningRecord],
        split: usize,
    ) -> PyResult<ControllerWarnings<'a>> {
        let (before, after) = warnings.split_at_checked(split).ok_or_else(|| {
            PyRuntimeError::new_err("terminal warning history was reset during session finish")
        })?;
        let terminal_start = self.terminal_warning_start.unwrap_or(warnings.len());
        let finish_len = terminal_start.checked_sub(split).ok_or_else(|| {
            PyRuntimeError::new_err("terminal warning history precedes worker completion")
        })?;
        let (finish, terminal) = after.split_at_checked(finish_len).ok_or_else(|| {
            PyRuntimeError::new_err("terminal warning history was reset during summary")
        })?;
        Ok(ControllerWarnings {
            before,
            finish,
            terminal,
        })
    }

    pub(in crate::independent::reporting) fn bind(
        &mut self,
        py: Python<'_>,
        result: &Py<NativeRunResult>,
        origin: SummaryOrigin,
    ) -> PyResult<()> {
        if !matches!(self.binding, Binding::Unbound) {
            return Err(PyRuntimeError::new_err(
                "terminal session result is already bound or closed",
            ));
        }
        self.binding = Binding::Active {
            result: result.clone_ref(py),
            origin,
        };
        Ok(())
    }

    fn active_result(&self, py: Python<'_>) -> Option<(Py<NativeRunResult>, SummaryOrigin)> {
        match &self.binding {
            Binding::Active { result, origin } => Some((result.clone_ref(py), *origin)),
            Binding::Unbound | Binding::Closed => None,
        }
    }

    pub(in crate::independent::reporting) fn consume_projection(&mut self) -> PyResult<()> {
        if self.projection == Projection::Consumed {
            return Err(PyRuntimeError::new_err(
                "terminal worker result is already projected",
            ));
        }
        self.projection = Projection::Consumed;
        Ok(())
    }

    pub(in crate::independent::reporting) fn close(&mut self) -> Option<Py<NativeRunResult>> {
        match std::mem::replace(&mut self.binding, Binding::Closed) {
            Binding::Active { result, .. } => Some(result),
            Binding::Unbound | Binding::Closed => None,
        }
    }

    pub(in crate::independent::reporting) fn clear(
        &mut self,
    ) -> (
        Option<Py<NativeRunResult>>,
        Option<Py<NativeWarningRecorder>>,
    ) {
        (self.close(), self.warnings.take())
    }

    pub(in crate::independent::reporting) fn traverse(
        &self,
        visit: &PyVisit<'_>,
    ) -> Result<(), PyTraverseError> {
        if let Binding::Active { result, .. } = &self.binding {
            visit.call(result)?;
        }
        visit.call(&self.warnings)?;
        Ok(())
    }
}

fn index<'py>(reporter: &Bound<'py, PyAny>) -> PyResult<Bound<'py, NativeSessionReports>> {
    Ok(reporter.getattr("_status_index")?.cast_into()?)
}

fn active_history<'py>(
    reporter: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, NativeSessionReports>>> {
    let reference = reporter
        .getattr("config")?
        .getattr("_vfy_terminal_history")?;
    if reference.is_none() {
        return Ok(None);
    }
    let Some(history) = reference.cast::<PyWeakrefReference>()?.upgrade() else {
        return Ok(None);
    };
    let history = history.cast_into::<NativeSessionReports>()?;
    Ok(super::registered_reporter(&history)
        .is_some_and(|active| active.bind(reporter.py()).is(reporter))
        .then_some(history))
}

fn result(reporter: &Bound<'_, PyAny>) -> PyResult<Option<Py<NativeRunResult>>> {
    Ok(active_history(reporter)?
        .and_then(|history| history.borrow().summary.active_result(reporter.py()))
        .map(|(result, _)| result))
}

pub(in crate::independent::reporting) fn publish_completed_worker_warnings(
    history: &Bound<'_, NativeSessionReports>,
    reporter: &Bound<'_, PyAny>,
) -> PyResult<()> {
    publish_worker_warnings(history, reporter, WorkerWarningPhase::Execution)
}

pub(in crate::independent) fn prepare_summary(reporter: &Bound<'_, PyAny>) -> PyResult<()> {
    if let Some(history) = active_history(reporter)? {
        publish_worker_warnings(&history, reporter, WorkerWarningPhase::Finish)?;
    }
    Ok(())
}

fn publish_worker_warnings(
    history: &Bound<'_, NativeSessionReports>,
    reporter: &Bound<'_, PyAny>,
    phase: WorkerWarningPhase,
) -> PyResult<()> {
    let py = history.py();
    let rows = {
        let mut owner = history.borrow_mut();
        let summary = &mut owner.summary;
        let Binding::Active {
            result,
            origin: SummaryOrigin::WorkerMerge { warning_split },
        } = &summary.binding
        else {
            return Ok(());
        };
        let recorder = summary
            .warnings
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("terminal warning recorder is not attached"))?;
        let (rows, count) = recorder.borrow(py).with_records(|warnings| {
            let controller = summary.warning_phases(warnings, *warning_split)?;
            let result = result.borrow(py);
            let rows = match phase {
                WorkerWarningPhase::Execution => {
                    result.worker_execution_warnings(controller.before)
                }
                WorkerWarningPhase::Finish => result.worker_finish_warnings(controller.finish),
            };
            Ok::<_, PyErr>((rows, warnings.len()))
        })?;
        if let WorkerWarningPhase::Finish = phase {
            summary.terminal_warning_start = Some(count);
        }
        rows
    };
    // Plug-in callbacks may inspect or change stats during publication.
    for row in rows {
        super::record_worker_warning(history, reporter, &row)?;
    }
    Ok(())
}

pub(in crate::independent) fn footer_state(
    reporter: &Bound<'_, PyAny>,
) -> PyResult<(bool, Option<crate::results::CollectOnlyCounts>)> {
    let Some(history) = active_history(reporter)? else {
        return Ok((false, None));
    };
    let history = history.borrow();
    Ok(match &history.summary.binding {
        Binding::Active {
            result,
            origin: SummaryOrigin::WorkerMerge { .. },
        } => (true, result.borrow(reporter.py()).collect_only_counts),
        Binding::Active { .. } => (true, None),
        Binding::Unbound | Binding::Closed => (false, None),
    })
}

pub(in crate::independent) fn write_footer(
    reporter: &Bound<'_, PyAny>,
    counts: Option<crate::results::CollectOnlyCounts>,
) -> PyResult<()> {
    if let Some(counts) = counts
        && let Some(index) = super::native_stats_owner(reporter)?
    {
        let previous = index.borrow_mut().terminal.worker_footer.replace(counts);
        let footer = reporter.call_method0("summary_stats");
        index.borrow_mut().terminal.worker_footer = previous;
        footer?;
    } else {
        reporter.call_method0("summary_stats")?;
    }
    Ok(())
}

pub(in crate::independent::reporting) fn is_active_reporter(
    reporter: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    Ok(active_history(reporter)?.is_some())
}

pub(in crate::independent) fn has_parallel_progress(reporter: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(index(reporter)?.borrow().terminal.parallel_progress())
}

fn refresh(reporter: &Bound<'_, PyAny>) -> PyResult<Option<Py<NativeRunResult>>> {
    let py = reporter.py();
    let Some(history) = active_history(reporter)? else {
        return Ok(None);
    };
    let (result, session) = {
        let history = history.borrow();
        (
            history.summary.active_result(py).map(|(result, _)| result),
            history
                .session
                .as_ref()
                .map(|session| session.clone_ref(py)),
        )
    };
    if let (Some(result), Some(session)) = (&result, session) {
        super::super::materialize_reports(py, session.bind(py), result, false)?;
    }
    Ok(result)
}

pub(in crate::independent::reporting) fn before(reporter: &Bound<'_, PyAny>) -> PyResult<()> {
    let Some(result) = refresh(reporter)? else {
        return Ok(());
    };
    let writer = reporter.getattr("_tw")?;
    let style = reporter
        .getattr("config")?
        .call_method1("getoption", ("tbstyle", "auto"))?
        .extract::<String>()?;
    for section in result
        .bind(reporter.py())
        .call_method1("failure_sections", ("all",))?
        .try_iter()?
    {
        let section = section?;
        if style == "no" {
            break;
        }
        let title = section.get_item(0)?.extract::<String>()?;
        reporter.call_method1("write_sep", ("=", &title))?;
        for failure in section.get_item(1)?.try_iter()? {
            let failure = failure?;
            // A representation whose text ends its own last line, such as a
            // native traceback, is written by pytest without an extra newline.
            let text = failure.get_item(1)?.str()?.extract::<String>()?;
            let text = text.strip_suffix('\n').unwrap_or(&text);
            if style == "line" && title == "FAILURES" {
                // pytest omits the headline and captured output in this style.
                writer.call_method1("line", (text,))?;
                continue;
            }
            reporter.call_method1("write_sep", ("_", failure.get_item(0)?))?;
            writer.call_method1("line", (text,))?;
            for capture in failure.get_item(2)?.try_iter()? {
                let capture = capture?;
                writer.call_method1("sep", ("-", capture.get_item(0)?))?;
                writer.call_method1("line", (capture.get_item(1)?,))?;
            }
        }
    }
    warning_summary(reporter)?;
    super::summary::capture_summary(reporter)
}

pub(in crate::independent::reporting) fn after(reporter: &Bound<'_, PyAny>) -> PyResult<()> {
    let Some(result) = result(reporter)? else {
        return Ok(());
    };
    durations(reporter, &result)?;
    reporter.call_method0("short_test_summary")?;
    warning_summary(reporter)
}

/// Write pytest's `--durations` section before the short test summary.
fn durations(reporter: &Bound<'_, PyAny>, result: &Py<NativeRunResult>) -> PyResult<()> {
    let config = reporter.getattr("config")?;
    let options = PyDict::new(reporter.py());
    for name in ["durations", "durations_min"] {
        options.set_item(
            name,
            config.call_method1("getoption", (name, reporter.py().None()))?,
        )?;
    }
    options.set_item("verbosity", config.call_method0("get_verbosity")?)?;
    let summary = {
        let result = result.borrow(reporter.py());
        crate::reporting::terminal_summary(result.record(), options.as_any())?
    };
    let Some(heading) = summary.duration_heading else {
        return Ok(());
    };
    reporter.call_method1("write_sep", ("=", heading))?;
    for line in summary.duration_lines {
        reporter.call_method1("write_line", (line,))?;
    }
    Ok(())
}

fn warning_summary(reporter: &Bound<'_, PyAny>) -> PyResult<()> {
    if !reporter
        .getattr("reportchars")?
        .extract::<String>()?
        .contains('w')
    {
        return Ok(());
    }
    live_warnings::show(reporter, &index(reporter)?)
}

fn warning_header<'py>(
    reporter: &Bound<'py, PyAny>,
    final_pass: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let title = if final_pass {
        "warnings summary (final)"
    } else {
        "warnings summary"
    };
    let markup = PyDict::new(reporter.py());
    markup.set_item("yellow", true)?;
    markup.set_item("bold", false)?;
    reporter.call_method("write_sep", ("=", title), Some(&markup))?;
    reporter.getattr("_tw")
}

fn write_warning_group(
    writer: &Bound<'_, PyAny>,
    message: &Bound<'_, PyAny>,
    locations: &str,
) -> PyResult<()> {
    let text = if locations.is_empty() {
        message.call_method0("rstrip")?
    } else {
        writer.call_method1("line", (locations,))?;
        let lines = message
            .call_method0("splitlines")?
            .extract::<Vec<String>>()?;
        let indented = lines
            .iter()
            .map(|line| format!("  {line}"))
            .collect::<Vec<_>>()
            .join("\n");
        PyString::new(writer.py(), &indented).call_method0("rstrip")?
    };
    writer.call_method1("line", (text,))?;
    writer.call_method0("line")?;
    Ok(())
}

fn warning_footer(writer: &Bound<'_, PyAny>) -> PyResult<()> {
    writer.call_method1(
        "line",
        ("-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html",),
    )?;
    Ok(())
}

fn collapsed_warning_locations(locations: Vec<String>) -> String {
    if locations.len() < 10 {
        return locations.join("\n");
    }
    let mut filenames: Vec<(String, usize)> = Vec::new();
    for location in locations {
        let path = location.split("::").next().unwrap_or(&location);
        if let Some((_, count)) = filenames.iter_mut().find(|(name, _)| name == path) {
            *count += 1;
        } else {
            filenames.push((path.to_owned(), 1));
        }
    }
    filenames
        .into_iter()
        .map(|(name, count)| {
            format!(
                "{name}: {count} warning{}",
                if count == 1 { "" } else { "s" }
            )
        })
        .collect::<Vec<_>>()
        .join("\n")
}

/// Calculate the final counts for the reporter's renderer.
pub(in crate::independent::reporting) fn summary_parts(
    reporter: &Bound<'_, PyAny>,
) -> PyResult<Option<crate::reporting::SummaryStats>> {
    use super::super::terminal_stats;

    let py = reporter.py();
    let Some(history) = active_history(reporter)? else {
        return Ok(None);
    };
    let (active, session) = {
        let history = history.borrow();
        (
            history.summary.active_result(py),
            history
                .session
                .as_ref()
                .map(|session| session.clone_ref(py)),
        )
    };
    let Some((result, origin)) = active else {
        // Collection can fail before any result is bound. Pytest still writes
        // a footer from the registered reporter's own buckets on this exit.
        if let Some(session) = session
            && session.bind(py).getattr("exitstatus")?.eq(3)?
        {
            return Ok(None);
        }
        return Err(PyRuntimeError::new_err(
            "terminal summary result is not bound",
        ));
    };
    if reporter
        .getattr("config")?
        .call_method1("getoption", ("collect_only", false))?
        .is_truthy()?
    {
        return match origin {
            SummaryOrigin::Serial => terminal_stats::live_collect_only_parts(reporter, None),
            SummaryOrigin::WorkerMerge { .. } => {
                let (collected, deselected) = {
                    let result = result.borrow(py);
                    if let Some(counts) = result.collect_only_counts {
                        (counts.collected, counts.deselected)
                    } else {
                        let record = result.record();
                        let deselected = record.deselected_nodeids.len();
                        (record.collected + deselected, deselected)
                    }
                };
                let errors = terminal_stats::bucket_count(reporter, "error")?;
                terminal_stats::collect_only_parts(
                    py,
                    || Ok(collected.into_pyobject(py)?.into_any()),
                    deselected,
                    errors,
                )
            }
        }
        .map(Some);
    }
    let warning_count = reporter
        .call_method1("_get_reports_to_display", ("warnings",))?
        .len()?;
    let options = PyDict::new(reporter.py());
    options.set_item("warning_count", warning_count)?;
    let result = result.borrow(reporter.py());
    let summary = crate::reporting::terminal_summary(result.record(), options.as_any())?;
    Ok(Some((summary.summary_parts, summary.main_color)))
}

#[cfg(test)]
mod tests;
