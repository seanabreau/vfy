//! Retain built-in pytest subtest reports in the executing Rust case.

use super::report::format_failure_representation;
use crate::reporting::python_text_from_python;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyList;
use std::sync::{
    Arc, Mutex, MutexGuard, PoisonError,
    atomic::{AtomicUsize, Ordering},
};
use vfy_core::test_execution::{
    CaseReportEvent, CaseResult, ExecutionOutcome, ExecutionPhase, PhaseResult, ReportSection,
    SkipLocation, SubtestContext, SubtestReportMetadata, SubtestResult, split_python_strip,
};

const PLUGIN_NAME: &str = "_vfy_fixture_subtest_hook";

pub(super) struct FixtureSubtestDispatch<'py> {
    observer: Bound<'py, FixtureSubtestObserver>,
    previous: Option<DispatchSubtests>,
    terminal: bool,
}

impl<'py> FixtureSubtestDispatch<'py> {
    pub(super) fn enter(items: &Bound<'py, PyAny>) -> PyResult<Option<Self>> {
        let Some(item) = items.try_iter()?.next().transpose()? else {
            return Ok(None);
        };
        let py = items.py();
        let config = item.getattr(intern!(py, "config"))?;
        let manager = config.getattr(intern!(py, "pluginmanager"))?;
        if !manager
            .call_method1(intern!(py, "hasplugin"), ("subtests",))?
            .is_truthy()?
        {
            return Ok(None);
        }
        let terminal = manager
            .call_method1(intern!(py, "hasplugin"), ("terminalreporter",))?
            .is_truthy()?;
        let plugin = manager.call_method1(intern!(py, "get_plugin"), (PLUGIN_NAME,))?;
        let observer = if plugin.is_none() {
            if manager
                .call_method1(intern!(py, "is_blocked"), (PLUGIN_NAME,))?
                .is_truthy()?
            {
                return Ok(None);
            }
            Bound::new(
                py,
                FixtureSubtestObserver {
                    dispatch: Mutex::new(None),
                },
            )?
        } else {
            plugin
                .getattr_opt(intern!(py, "observer"))?
                .and_then(|observer| observer.cast_into::<FixtureSubtestObserver>().ok())
                .ok_or_else(|| {
                    PyRuntimeError::new_err("pytest-native subtest observer name is already in use")
                })?
        };
        let previous = observer
            .get()
            .dispatch()
            .replace(DispatchSubtests::default());
        let dispatch = Self {
            observer,
            previous,
            terminal,
        };
        if plugin.is_none() {
            py.import("vfy._pytest.subtest_support")?.call_method1(
                "install_fixture_subtest_hook",
                (&config, PLUGIN_NAME, &dispatch.observer),
            )?;
        } else {
            ensure_outermost(&manager, &plugin)?;
        }
        Ok(Some(dispatch))
    }

    pub(super) fn start(&self, nodeid: &str) -> ActiveFixtureSubtests<'_> {
        let observer = self.observer.get();
        if let Some(dispatch) = observer.dispatch().as_mut() {
            dispatch.pending = Some(PendingSubtests {
                nodeid: nodeid.to_owned(),
                reports: Vec::new(),
                legacy_depth: None,
            });
        }
        ActiveFixtureSubtests {
            observer,
            terminal: self.terminal,
        }
    }
}

impl Drop for FixtureSubtestDispatch<'_> {
    fn drop(&mut self) {
        *self.observer.get().dispatch() = self.previous.take();
    }
}

fn ensure_outermost(manager: &Bound<'_, PyAny>, plugin: &Bound<'_, PyAny>) -> PyResult<()> {
    let py = manager.py();
    let implementations = manager
        .getattr(intern!(py, "hook"))?
        .getattr(intern!(py, "pytest_runtest_logreport"))?
        .call_method0(intern!(py, "get_hookimpls"))?
        .cast_into::<PyList>()?;
    // Pluggy enters wrappers in reverse order. A newly registered tryfirst
    // wrapper must finish before we read the report on subsequent dispatches.
    if !implementations.is_empty()
        && !implementations
            .get_item(implementations.len() - 1)?
            .getattr(intern!(py, "plugin"))?
            .is(plugin)
    {
        manager.call_method1(intern!(py, "unregister"), (plugin,))?;
        manager.call_method1(intern!(py, "register"), (plugin, PLUGIN_NAME))?;
    }
    Ok(())
}

#[pyclass(frozen)]
pub(super) struct FixtureSubtestObserver {
    dispatch: Mutex<Option<DispatchSubtests>>,
}

#[derive(Default)]
struct DispatchSubtests {
    pending: Option<PendingSubtests>,
}

struct PendingSubtests {
    nodeid: String,
    reports: Vec<SubtestResult>,
    legacy_depth: Option<Arc<AtomicUsize>>,
}

impl FixtureSubtestObserver {
    fn dispatch(&self) -> MutexGuard<'_, Option<DispatchSubtests>> {
        self.dispatch.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[pymethods]
impl FixtureSubtestObserver {
    fn record(&self, report: &Bound<'_, PyAny>) -> PyResult<()> {
        {
            let dispatch = self.dispatch();
            let Some(dispatch) = dispatch.as_ref() else {
                return Ok(());
            };
            if dispatch
                .pending
                .as_ref()
                .and_then(|case| case.legacy_depth.as_ref())
                .is_some_and(|depth| depth.load(Ordering::Relaxed) != 0)
            {
                return Ok(());
            }
        }
        let nodeid: String = report.getattr("nodeid")?.extract()?;
        {
            let dispatch = self.dispatch();
            if dispatch
                .as_ref()
                .and_then(|dispatch| dispatch.pending.as_ref())
                .is_none_or(|case| case.nodeid != nodeid)
            {
                return Err(PyRuntimeError::new_err(format!(
                    "subtest report has no active pytest-native case: {nodeid}"
                )));
            }
        }
        let child = snapshot(report)?;
        let mut dispatch = self.dispatch();
        let pending = dispatch
            .as_mut()
            .and_then(|dispatch| dispatch.pending.as_mut())
            .filter(|case| case.nodeid == nodeid)
            .ok_or_else(|| {
                PyRuntimeError::new_err(format!(
                    "subtest report lost its active pytest-native case: {nodeid}"
                ))
            })?;
        pending.reports.push(child);
        Ok(())
    }
}

pub(super) struct ActiveFixtureSubtests<'a> {
    observer: &'a FixtureSubtestObserver,
    terminal: bool,
}

impl ActiveFixtureSubtests<'_> {
    pub(super) fn take_reports(&self) -> Vec<SubtestResult> {
        self.observer
            .dispatch()
            .as_mut()
            .and_then(|dispatch| dispatch.pending.as_mut())
            .map_or_else(Vec::new, |case| std::mem::take(&mut case.reports))
    }

    pub(super) fn legacy_depth(&self) -> Option<Arc<AtomicUsize>> {
        self.observer
            .dispatch()
            .as_mut()
            .and_then(|dispatch| dispatch.pending.as_mut())
            .map(|case| Arc::clone(case.legacy_depth.get_or_insert_with(Arc::default)))
    }
}

impl Drop for ActiveFixtureSubtests<'_> {
    fn drop(&mut self) {
        if let Some(dispatch) = self.observer.dispatch().as_mut() {
            dispatch.pending.take();
        }
    }
}

pub(super) struct LegacySubtestForwarding<'a>(&'a AtomicUsize);

impl<'a> LegacySubtestForwarding<'a> {
    pub(super) fn start(depth: &'a AtomicUsize) -> Self {
        depth.fetch_add(1, Ordering::Relaxed);
        Self(depth)
    }
}

impl Drop for LegacySubtestForwarding<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

fn snapshot(report: &Bound<'_, PyAny>) -> PyResult<SubtestResult> {
    let longrepr = report.getattr("longrepr")?;
    let reason = report.getattr_opt("wasxfail")?;
    let outcome = match (
        report.getattr("outcome")?.extract::<&str>()?,
        reason.is_some(),
    ) {
        ("passed", false) => ExecutionOutcome::Passed,
        ("passed", true) => ExecutionOutcome::XPassed,
        ("failed", _) => ExecutionOutcome::Failed,
        ("skipped", false) => ExecutionOutcome::Skipped,
        ("skipped", true) => ExecutionOutcome::XFailed,
        (outcome, _) => {
            return Err(PyValueError::new_err(format!(
                "invalid subtest outcome: {outcome}"
            )));
        }
    };
    let mut exception = reason.as_ref().map(python_text_from_python).transpose()?;
    let skip_location = if outcome == ExecutionOutcome::Skipped {
        let (path, line, message): (String, usize, Py<PyAny>) = longrepr.extract()?;
        exception = Some(python_text_from_python(message.bind(report.py()))?);
        Some(SkipLocation { path, line })
    } else {
        None
    };
    if outcome == ExecutionOutcome::Failed && exception.is_none() {
        let crash = longrepr
            .getattr_opt("reprcrash")?
            .filter(|value| !value.is_none());
        let message = match crash {
            Some(crash) => crash.getattr("message")?,
            None => longrepr.str()?.into_any(),
        };
        exception = Some(python_text_from_python(&message)?);
    }
    let rendered = if longrepr.is_none() {
        String::new()
    } else {
        format_failure_representation(report.py(), &longrepr)?
    };
    let (terminal_lead, detail) = split_python_strip(&rendered);
    let description = report.call_method0("_sub_test_description")?.extract()?;
    let context = report.getattr("context")?;
    let sections: Vec<(String, String)> = report.getattr("sections")?.extract()?;
    Ok(SubtestResult {
        outcome,
        context: description,
        exception,
        detail: detail.to_owned(),
        skip_location,
        terminal_lead: terminal_lead.to_owned(),
        report: Some(Box::new(SubtestReportMetadata {
            context: SubtestContext {
                msg: context.getattr("msg")?.extract()?,
                kwargs: context
                    .getattr("kwargs")?
                    .call_method0("items")?
                    .try_iter()?
                    .map(|item| item?.extract())
                    .collect::<PyResult<_>>()?,
            },
            duration_ms: report.getattr("duration")?.extract::<f64>()? * 1_000.0,
            start: report.getattr("start")?.extract()?,
            stop: report.getattr("stop")?.extract()?,
            stdout: report.getattr("capstdout")?.extract()?,
            stderr: report.getattr("capstderr")?.extract()?,
            log: report.getattr("caplog")?.extract()?,
            report_sections: Some(
                sections
                    .into_iter()
                    .map(|(name, content)| ReportSection { name, content })
                    .collect(),
            ),
            report_summary: None,
        })),
    })
}

/// Store child events before their containing phase, preserving any legacy call reports.
pub(super) fn retain_phase_subtests(
    case: &mut CaseResult,
    reports: Vec<SubtestResult>,
    legacy: Vec<SubtestResult>,
) {
    if reports.is_empty() && case.report_events().is_empty() {
        if !legacy.is_empty() {
            case.set_subtests(legacy.into_boxed_slice());
        }
        return;
    }
    let mut events = case.take_report_events().into_vec();
    let mut children = case.take_subtests().into_vec();
    let current = case.phases.len() - 1;
    let next = events
        .iter()
        .rev()
        .find_map(|event| match event {
            CaseReportEvent::Phase(index) => Some(index + 1),
            CaseReportEvent::Subtest(_) => None,
        })
        .unwrap_or(0);
    for index in next..current {
        if next == 0 && case.phases[index].phase == ExecutionPhase::Call {
            events.extend((0..children.len()).map(CaseReportEvent::Subtest));
        }
        events.push(CaseReportEvent::Phase(index));
    }
    for report in reports.into_iter().chain(legacy) {
        events.push(CaseReportEvent::Subtest(children.len()));
        children.push(report);
    }
    events.push(CaseReportEvent::Phase(current));
    case.set_subtests(children.into_boxed_slice());
    case.set_report_events(events.into_boxed_slice());
}

pub(super) fn retain_call_subtests(
    case: &mut CaseResult,
    mut phase: PhaseResult,
    fixture: Option<&ActiveFixtureSubtests<'_>>,
    legacy: Vec<SubtestResult>,
) {
    let reports = fixture.map_or_else(Vec::new, ActiveFixtureSubtests::take_reports);
    // Pytest reclassifies a passing parent when its terminal status hook sees
    // failures already reported by the built-in fixture.
    if fixture.is_some_and(|active| active.terminal) {
        classify_parent(&mut phase, case.subtests().iter().chain(&reports));
    }
    case.phases.push(phase);
    retain_phase_subtests(case, reports, legacy);
}

fn classify_parent<'a>(phase: &mut PhaseResult, reports: impl Iterator<Item = &'a SubtestResult>) {
    if phase.outcome == ExecutionOutcome::Passed {
        let failures = reports
            .filter(|report| report.outcome == ExecutionOutcome::Failed)
            .count();
        if failures != 0 {
            let suffix = if failures == 1 { "" } else { "s" };
            let reason = format!("contains {failures} failed subtest{suffix}");
            phase.outcome = ExecutionOutcome::Failed;
            phase.append_detail(&reason);
            phase.set_exception(Some(reason));
        }
    }
}
