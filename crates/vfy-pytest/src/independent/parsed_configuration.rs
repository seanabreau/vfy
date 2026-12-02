//! Retain a parsed configuration through the pytester fixture's finalizer.

use super::lifecycle::{Context, state::InvocationState};
use super::prepare_commandline_owned;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::rc::Rc;

#[pyclass(module = "vfy._native._pytest", unsendable)]
pub(crate) struct NativeParsedConfiguration {
    context: Option<Context>,
}

#[pymethods]
impl NativeParsedConfiguration {
    #[new]
    fn new(
        py: Python<'_>,
        root: &str,
        arguments: &Bound<'_, PyAny>,
        plugins: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let options = PyDict::new(py);
        options.set_item("_arguments", arguments)?;
        options.set_item("_invocation_plugins", plugins)?;
        let mut prepared = prepare_commandline_owned(
            py,
            root,
            &[],
            Some(&options),
            None,
            Rc::new(InvocationState::new()),
        )?;
        Ok(Self {
            context: prepared.collector.context.take(),
        })
    }

    #[getter]
    fn config(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        let context = self.context.as_ref().ok_or_else(closed)?;
        Ok(context.config.clone_ref(py))
    }

    fn configure(slf: &Bound<'_, Self>) -> PyResult<()> {
        let py = slf.py();
        let context = slf
            .borrow()
            .context
            .as_ref()
            .ok_or_else(closed)?
            .clone_ref(py);
        if context
            .config
            .bind(py)
            .getattr("_configured")?
            .is_truthy()?
        {
            return Ok(());
        }
        context.initialize_reports(py)?;
        context.configure(py)
    }

    fn close(slf: &Bound<'_, Self>) -> PyResult<()> {
        let context = slf.borrow_mut().context.take();
        context.map_or(Ok(()), |context| context.close(slf.py()))
    }

    #[expect(
        clippy::needless_pass_by_value,
        reason = "PyO3 passes GC visitors by value"
    )]
    fn __traverse__(&self, visit: pyo3::PyVisit<'_>) -> Result<(), pyo3::PyTraverseError> {
        if let Some(context) = self.context.as_ref() {
            context.traverse(&visit)?;
        }
        Ok(())
    }

    fn __clear__(slf: &Bound<'_, Self>) {
        let context = slf.borrow_mut().context.take();
        drop(context);
    }
}

fn closed() -> PyErr {
    PyRuntimeError::new_err("pytester configuration is closed")
}
