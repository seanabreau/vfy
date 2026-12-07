//! Explain private pytest imports made by installed third-party plug-ins.

use super::{PluginOrigin, entrypoints};
use pyo3::exceptions::PyModuleNotFoundError;
use pyo3::prelude::*;
use std::path::PathBuf;

pub(super) fn for_entry(
    error: PyErr,
    name: &str,
    module: &str,
    distribution: &Bound<'_, PyAny>,
    origin: PluginOrigin,
) -> PyErr {
    let py = distribution.py();
    let Some(missing) = missing_private_module(py, &error) else {
        return error;
    };
    let result = diagnostic(&error, &missing, name, module, distribution, origin);
    with_cause(py, error, result)
}

pub(super) fn for_module(
    error: PyErr,
    py: Python<'_>,
    module: &str,
    origin: PluginOrigin,
) -> PyErr {
    let Some(missing) = missing_private_module(py, &error) else {
        return error;
    };
    let result = (|| -> PyResult<_> {
        for (name, entry, distribution) in entrypoints(py)? {
            if entry.bind(py).getattr("module")?.extract::<String>()? != module {
                continue;
            }
            if let Some(diagnostic) = diagnostic(
                &error,
                &missing,
                &name,
                module,
                distribution.bind(py),
                origin,
            )? {
                return Ok(Some(diagnostic));
            }
        }
        Ok(None)
    })();
    with_cause(py, error, result)
}

fn missing_private_module(py: Python<'_>, error: &PyErr) -> Option<String> {
    if !error.is_instance_of::<PyModuleNotFoundError>(py) {
        return None;
    }
    error
        .value(py)
        .getattr("name")
        .and_then(|name| name.extract::<String>())
        .ok()
        .filter(|name| {
            name.strip_prefix("_pytest.")
                .is_some_and(|suffix| !suffix.is_empty())
        })
}

fn diagnostic(
    error: &PyErr,
    missing: &str,
    name: &str,
    module: &str,
    distribution: &Bound<'_, PyAny>,
    origin: PluginOrigin,
) -> PyResult<Option<PyErr>> {
    if !failed_in_distribution(error, distribution)? {
        return Ok(None);
    }
    let owner: String = distribution
        .getattr("metadata")?
        .get_item("Name")?
        .extract()?;
    let version: String = distribution.getattr("version")?.extract()?;
    let source = match origin {
        PluginOrigin::Autoload => "pytest plug-in autoload",
        PluginOrigin::CommandLine => "a command-line -p request",
        PluginOrigin::ConfigAddopts => "a -p request in pytest addopts",
        PluginOrigin::EnvironmentAddopts => "a -p request in PYTEST_ADDOPTS",
        PluginOrigin::EnvironmentPlugins => "PYTEST_PLUGINS",
        PluginOrigin::Declaration => "a pytest_plugins declaration",
        PluginOrigin::Internal => "an explicit plug-in request",
    };
    let action = if matches!(origin, PluginOrigin::Autoload) {
        format!("Add `-p no:{name}` to run without this plug-in.")
    } else {
        format!(
            "Remove the explicit plug-in request and its options. \
             Add `-p no:{name}` to prevent autoload."
        )
    };
    Ok(Some(crate::UnsupportedFeatureError::new_err(format!(
        "Cannot load {owner} {version} (entry point '{name}', module '{module}') from {source}. \
         The native engine does not provide the private pytest module '{missing}' ({error}). \
         {action} To use this plug-in, run the suite with pytest."
    ))))
}

fn failed_in_distribution(error: &PyErr, distribution: &Bound<'_, PyAny>) -> PyResult<bool> {
    let Some(traceback) = error.traceback(distribution.py()) else {
        return Ok(false);
    };
    let mut traceback = traceback.into_any();
    let mut frames = vec![traceback.getattr("tb_frame")?];
    loop {
        let next = traceback.getattr("tb_next")?;
        if next.is_none() {
            break;
        }
        frames.push(next.getattr("tb_frame")?);
        traceback = next;
    }
    // The innermost frame must belong to this installation. An entry point can
    // resolve to a project-local shadow or fail inside an unrelated dependency.
    // pytest's `py` compatibility module re-exports `_pytest._py`, so a plug-in's
    // `import py.path` fails in that module on the plug-in's behalf.
    let mut frames = frames.into_iter().rev();
    let frame = loop {
        let Some(frame) = frames.next() else {
            return Ok(false);
        };
        let module = frame.getattr("f_globals")?.get_item("__name__").ok();
        if !module.is_some_and(|name| name.eq("py").unwrap_or(false)) {
            break frame;
        }
    };
    let filename: PathBuf = frame.getattr("f_code")?.getattr("co_filename")?.extract()?;
    let Ok(filename) = filename.canonicalize() else {
        return Ok(false);
    };
    let files = distribution.getattr("files")?;
    if !files.is_none() {
        for file in files.try_iter()? {
            let path: PathBuf = distribution
                .call_method1("locate_file", (file?,))?
                .extract()?;
            if path.canonicalize().is_ok_and(|path| path == filename) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn with_cause(py: Python<'_>, error: PyErr, diagnostic: PyResult<Option<PyErr>>) -> PyErr {
    if let Ok(Some(diagnostic)) = diagnostic {
        diagnostic.set_cause(py, Some(error));
        diagnostic
    } else {
        error
    }
}
