//! Retain built-in pytest subtest reports in the executing Rust case.

use super::report::format_failure_representation;
use crate::reporting::python_text_from_python;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use std::sync::{
    Arc, Mutex, MutexGuard, PoisonError,
    atomic::{AtomicUsize, Ordering},
};
use vfy_core::test_execution::{
    CaseReportEvent, CaseResult, ExecutionOutcome, ExecutionPhase, PhaseResult, ReportSection,
    SkipLocation, SubtestContext, SubtestReportMetadata, SubtestResult, split_python_strip,
};

const PLUGIN_NAME: &str = "_vfy_fixture_subtest_hook";

pub(super) struct FixtureSubtestHook<'py> {
    manager: Bound<'py, PyAny>,
    plugin: Bound<'py, PyAny>,
    observer: Bound<'py, FixtureSubtestObserver>,
}

impl<'py> FixtureSubtestHook<'py> {
    pub(super) fn install(items: &Bound<'py, PyAny>) -> PyResult<Option<Self>> {
        let Some(item) = items.try_iter()?.next().transpose()? else {
            return Ok(None);
        };
        let py = items.py();
        let manager = item.getattr("config")?.getattr("pluginmanager")?;
        if !manager
            .call_method1("hasplugin", ("subtests",))?
            .is_truthy()?
        {
            return Ok(None);
        }
        let terminal = manager
            .call_method1("hasplugin", ("terminalreporter",))?
            .is_truthy()?;
        let observer = Bound::new(
            py,
            FixtureSubtestObserver {
                terminal,
                active: Mutex::new(None),
                legacy_depth: Arc::new(AtomicUsize::new(0)),
            },
        )?;
        let plugin = py
            .import("vfy._pytest.subtest_support")?
            .getattr("FixtureSubtestHook")?
            .call1((observer.getattr("record")?,))?;
        manager.call_method1("register", (&plugin, PLUGIN_NAME))?;
        Ok(Some(Self {
            manager,
            plugin,
            observer,
        }))
    }

    pub(super) fn start(&self, nodeid: &str) -> ActiveFixtureSubtests<'_> {
        let observer = self.observer.get();
        *observer.active() = Some(PendingSubtests {
            nodeid: nodeid.to_owned(),
            reports: Vec::new(),
        });
        ActiveFixtureSubtests(observer)
    }
}

impl Drop for FixtureSubtestHook<'_> {
    fn drop(&mut self) {
        let _ = self.manager.call_method1("unregister", (&self.plugin,));
    }
}

#[pyclass(frozen)]
pub(super) struct FixtureSubtestObserver {
    terminal: bool,
    active: Mutex<Option<PendingSubtests>>,
    legacy_depth: Arc<AtomicUsize>,
}

struct PendingSubtests {
    nodeid: String,
    reports: Vec<SubtestResult>,
}

impl FixtureSubtestObserver {
    fn active(&self) -> MutexGuard<'_, Option<PendingSubtests>> {
        self.active.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[pymethods]
impl FixtureSubtestObserver {
    fn record(&self, report: &Bound<'_, PyAny>) -> PyResult<()> {
        if self.legacy_depth.load(Ordering::Relaxed) != 0 {
            return Ok(());
        }
        let nodeid: String = report.getattr("nodeid")?.extract()?;
        {
            let active = self.active();
            if active.as_ref().is_none_or(|state| state.nodeid != nodeid) {
                return Err(PyRuntimeError::new_err(format!(
                    "subtest report has no active pytest-native case: {nodeid}"
                )));
            }
        }
        let child = snapshot(report)?;
        let mut active = self.active();
        let pending = active
            .as_mut()
            .filter(|state| state.nodeid == nodeid)
            .ok_or_else(|| {
                PyRuntimeError::new_err(format!(
                    "subtest report lost its active pytest-native case: {nodeid}"
                ))
            })?;
        pending.reports.push(child);
        Ok(())
    }
}

pub(super) struct ActiveFixtureSubtests<'a>(&'a FixtureSubtestObserver);

impl ActiveFixtureSubtests<'_> {
    pub(super) fn take_reports(&self) -> Vec<SubtestResult> {
        self.0
            .active()
            .as_mut()
            .map_or_else(Vec::new, |state| std::mem::take(&mut state.reports))
    }

    pub(super) fn legacy_depth(&self) -> Arc<AtomicUsize> {
        Arc::clone(&self.0.legacy_depth)
    }
}

impl Drop for ActiveFixtureSubtests<'_> {
    fn drop(&mut self) {
        self.0.active().take();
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
    if fixture.is_some_and(|active| active.0.terminal) {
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
