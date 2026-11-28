//! Explain the known pytest-sugar import failure without hiding other plug-in errors.

use super::{PluginOrigin, installed_distribution};
use pyo3::exceptions::PyModuleNotFoundError;
use pyo3::prelude::*;
use std::path::{Path, PathBuf};

const SUGAR_DISTRIBUTION: &str = "pytest-sugar";
const SUGAR_ENTRY_POINT: &str = "sugar";
const SUGAR_MODULE: &str = "pytest_sugar";
const SUGAR_FILE: &str = "pytest_sugar.py";
const MISSING_SHIM: &str = "_pytest.main";
const REMOVE_REQUEST: &str =
    "Remove the explicit pytest-sugar request and its reporter options, then use `-p no:sugar`.";

pub(super) fn for_entry(
    error: PyErr,
    py: Python<'_>,
    name: &str,
    entry: &Py<PyAny>,
    distribution: &Py<PyAny>,
    origin: PluginOrigin,
) -> PyErr {
    if name != SUGAR_ENTRY_POINT || !is_missing_shim(py, &error) {
        return error;
    }
    let diagnostic = (|| -> PyResult<_> {
        if entry.bind(py).getattr("value")?.extract::<String>()? != SUGAR_MODULE {
            return Ok(None);
        }
        sugar_diagnostic(distribution.bind(py), &error, origin)
    })();
    with_cause(py, error, diagnostic)
}

pub(super) fn for_module(
    error: PyErr,
    py: Python<'_>,
    module: &str,
    origin: PluginOrigin,
) -> PyErr {
    if module != SUGAR_MODULE || !is_missing_shim(py, &error) {
        return error;
    }
    let diagnostic = (|| -> PyResult<_> {
        let Some(distribution) = installed_distribution(py, SUGAR_DISTRIBUTION)? else {
            return Ok(None);
        };
        for entry in distribution.getattr("entry_points")?.try_iter()? {
            let entry = entry?;
            if entry.getattr("group")?.extract::<String>()? == "pytest11"
                && entry.getattr("name")?.extract::<String>()? == SUGAR_ENTRY_POINT
                && entry.getattr("value")?.extract::<String>()? == SUGAR_MODULE
            {
                return sugar_diagnostic(&distribution, &error, origin);
            }
        }
        Ok(None)
    })();
    with_cause(py, error, diagnostic)
}

fn is_missing_shim(py: Python<'_>, error: &PyErr) -> bool {
    error.is_instance_of::<PyModuleNotFoundError>(py)
        && error
            .value(py)
            .getattr("name")
            .and_then(|name| name.extract::<String>())
            .is_ok_and(|name| name == MISSING_SHIM)
}

fn sugar_diagnostic(
    distribution: &Bound<'_, PyAny>,
    error: &PyErr,
    origin: PluginOrigin,
) -> PyResult<Option<PyErr>> {
    let owner: String = distribution
        .getattr("metadata")?
        .get_item("Name")?
        .extract()?;
    if owner.to_ascii_lowercase().replace(['_', '.'], "-") != SUGAR_DISTRIBUTION {
        return Ok(None);
    }
    let files = distribution.getattr("files")?;
    if files.is_none() {
        return Ok(None);
    }
    for file in files.try_iter()? {
        let file = file?;
        if file.str()?.to_str()? != SUGAR_FILE {
            continue;
        }
        let owned_path: PathBuf = distribution
            .call_method1("locate_file", (file,))?
            .extract()?;
        if !failed_in_sugar(distribution.py(), error, &owned_path)? {
            return Ok(None);
        }
        let version: String = distribution.getattr("version")?.extract()?;
        let (source, action) = match origin {
            PluginOrigin::Autoload => (
                "pytest plug-in autoload",
                "Use `vfy test --engine=native --no-cov -p no:sugar tests` to run without the reporter.",
            ),
            PluginOrigin::CommandLine => ("a command-line -p request", REMOVE_REQUEST),
            PluginOrigin::ConfigAddopts => ("a -p request in pytest addopts", REMOVE_REQUEST),
            PluginOrigin::EnvironmentAddopts => ("a -p request in PYTEST_ADDOPTS", REMOVE_REQUEST),
            PluginOrigin::EnvironmentPlugins => ("PYTEST_PLUGINS", REMOVE_REQUEST),
            PluginOrigin::Declaration => ("a pytest_plugins declaration", REMOVE_REQUEST),
            PluginOrigin::Internal => ("an explicit plug-in request", REMOVE_REQUEST),
        };
        return Ok(Some(crate::UnsupportedFeatureError::new_err(format!(
            "Cannot load {SUGAR_DISTRIBUTION} {version} (entry point '{SUGAR_ENTRY_POINT}', module \
             '{SUGAR_MODULE}') from {source}. The native engine does not provide the private pytest \
             module '{MISSING_SHIM}' ({error}). {action} For active reporting, use pytest with a \
             compatible pytest-sugar release."
        ))));
    }
    Ok(None)
}

fn failed_in_sugar(py: Python<'_>, error: &PyErr, owned_path: &Path) -> PyResult<bool> {
    let Some(traceback) = error.traceback(py) else {
        return Ok(false);
    };
    let mut traceback = traceback.into_any();
    loop {
        let next = traceback.getattr("tb_next")?;
        if next.is_none() {
            break;
        }
        traceback = next;
    }
    // An entry point can resolve to a project-local module. The innermost frame
    // also distinguishes Sugar's own import from an import in its dependency.
    let frame = traceback.getattr("tb_frame")?;
    let module: String = frame
        .getattr("f_globals")?
        .get_item("__name__")?
        .extract()?;
    let filename: PathBuf = frame.getattr("f_code")?.getattr("co_filename")?.extract()?;
    Ok(module == SUGAR_MODULE
        && owned_path
            .canonicalize()
            .is_ok_and(|owned| filename.canonicalize().is_ok_and(|actual| actual == owned)))
}

fn with_cause(py: Python<'_>, error: PyErr, diagnostic: PyResult<Option<PyErr>>) -> PyErr {
    if let Ok(Some(diagnostic)) = diagnostic {
        diagnostic.set_cause(py, Some(error));
        diagnostic
    } else {
        error
    }
}
