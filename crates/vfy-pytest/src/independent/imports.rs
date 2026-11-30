//! Module identity and search-path policy for independent collection.

use std::path::{Path, PathBuf};

use pyo3::exceptions::{PyImportError, PyImportWarning, PyValueError};
use pyo3::prelude::*;

#[derive(Clone, Copy)]
pub(super) enum ImportPurpose {
    Conftest,
    TestModule,
    /// Doctest modules report their import exception without pytest's module wrapper.
    Doctest,
}

impl ImportPurpose {
    const fn as_str(self) -> &'static str {
        match self {
            Self::Conftest => "conftest",
            Self::TestModule => "test_module",
            Self::Doctest => "doctest",
        }
    }
}

pub(super) fn load_module(
    py: Python<'_>,
    path: &Path,
    root: &Path,
    options: ImportOptions,
    purpose: ImportPurpose,
) -> PyResult<Py<PyAny>> {
    let plan = ImportPlan::new(py, path, root, options)?;
    if matches!(purpose, ImportPurpose::Conftest)
        && plan.module_name == "conftest"
        && path.file_name().is_some_and(|name| name == "conftest.py")
    {
        let modules = py.import("sys")?.getattr("modules")?;
        if modules.contains("conftest")? {
            modules.del_item("conftest")?;
        }
    }
    Ok(py
        .import("vfy.independent.imports")?
        .call_method1(
            "load_module",
            (
                plan.module_name,
                path.to_string_lossy().as_ref(),
                plan.search_directory
                    .map(|path| path.to_string_lossy().into_owned()),
                options.mode.as_str(),
                purpose.as_str(),
            ),
        )?
        .unbind())
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
enum ImportMode {
    #[default]
    Prepend,
    Append,
    Importlib,
}

impl ImportMode {
    fn parse(value: &str) -> Result<Self, String> {
        match value {
            "prepend" => Ok(Self::Prepend),
            "append" => Ok(Self::Append),
            "importlib" => Ok(Self::Importlib),
            _ => Err(format!(
                "invalid import mode {value:?}; choose prepend, append, or importlib"
            )),
        }
    }

    const fn as_str(self) -> &'static str {
        match self {
            Self::Prepend => "prepend",
            Self::Append => "append",
            Self::Importlib => "importlib",
        }
    }
}

#[derive(Clone, Copy, Default)]
pub(super) struct ImportOptions {
    mode: ImportMode,
    consider_namespace_packages: bool,
}

impl ImportOptions {
    pub(super) fn from_config(config: &Bound<'_, PyAny>) -> PyResult<Self> {
        let mode = config
            .call_method1("getoption", ("import_mode", "prepend"))?
            .extract::<String>()?;
        Ok(Self {
            mode: ImportMode::parse(&mode).map_err(crate::IndependentUsageError::new_err)?,
            consider_namespace_packages: config
                .call_method1("getini", ("consider_namespace_packages",))?
                .extract()?,
        })
    }
}

struct ImportPlan {
    module_name: String,
    search_directory: Option<PathBuf>,
}

impl ImportPlan {
    fn new(py: Python<'_>, path: &Path, root: &Path, options: ImportOptions) -> PyResult<Self> {
        let stem = path
            .file_stem()
            .and_then(|value| value.to_str())
            .ok_or_else(|| {
                PyValueError::new_err(format!(
                    "cannot determine Python module name for {}",
                    path.display()
                ))
            })?;
        let mut parts = vec![stem.to_owned()];
        let mut parent = path.parent();
        while let Some(directory) = parent {
            if !directory.join("__init__.py").is_file() {
                break;
            }
            let part = directory
                .file_name()
                .and_then(|value| value.to_str())
                .ok_or_else(|| {
                    PyValueError::new_err(format!(
                        "invalid package directory {}",
                        directory.display()
                    ))
                })?;
            parts.push(part.to_owned());
            parent = directory.parent();
        }
        if options.consider_namespace_packages
            && let Some(start) = parent
            && let Some(plan) = Self::namespace_plan(py, path, start, options.mode)?
        {
            return Ok(plan);
        }
        parts.reverse();
        if options.mode == ImportMode::Importlib && parts.len() == 1 {
            let relative = path.strip_prefix(root).unwrap_or(path);
            let without_suffix = relative.with_extension("");
            parts = without_suffix
                .components()
                .filter_map(|component| match component {
                    std::path::Component::Normal(value) => {
                        Some(value.to_string_lossy().replace('.', "_"))
                    }
                    _ => None,
                })
                .collect();
        }
        // A package initializer imports as its package, as in pytest.
        if parts.len() > 1 && parts.last().is_some_and(|part| part == "__init__") {
            parts.pop();
        }
        Ok(Self {
            module_name: parts.join("."),
            search_directory: if options.mode == ImportMode::Importlib {
                None
            } else {
                parent.map(Path::to_path_buf)
            },
        })
    }

    fn namespace_plan(
        py: Python<'_>,
        path: &Path,
        start: &Path,
        mode: ImportMode,
    ) -> PyResult<Option<Self>> {
        let without_suffix = path.with_extension("");
        let find_spec = py.import("importlib.util")?.getattr("find_spec")?;
        for candidate in start.ancestors() {
            let Ok(relative) = without_suffix.strip_prefix(candidate) else {
                continue;
            };
            let mut parts: Vec<_> = relative.iter().map(|part| part.to_string_lossy()).collect();
            if parts.last().is_some_and(|part| part == "__init__") {
                parts.pop();
            }
            if parts.is_empty() {
                continue;
            }
            let module_name = parts.join(".");
            if spec_matches_path(&find_spec, &module_name, path)? {
                return Ok(Some(Self {
                    module_name,
                    search_directory: (mode != ImportMode::Importlib).then(|| candidate.into()),
                }));
            }
        }
        Ok(None)
    }
}

fn spec_matches_path(find_spec: &Bound<'_, PyAny>, name: &str, path: &Path) -> PyResult<bool> {
    let spec = match find_spec.call1((name,)) {
        Ok(spec) if !spec.is_none() => spec,
        Ok(_) => return Ok(false),
        Err(error)
            if error.is_instance_of::<PyImportError>(find_spec.py())
                || error.is_instance_of::<PyValueError>(find_spec.py())
                || error.is_instance_of::<PyImportWarning>(find_spec.py()) =>
        {
            return Ok(false);
        }
        Err(error) => return Err(error),
    };
    let origin = spec.getattr("origin")?;
    if origin.is_truthy()? {
        return Ok(origin.extract::<PathBuf>()? == path);
    }
    let locations = spec.getattr("submodule_search_locations")?;
    if locations.is_truthy()? {
        for location in locations.try_iter()? {
            if location?.extract::<PathBuf>()? == path {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

impl super::Collector<'_> {
    pub(super) fn refresh_import_options(&mut self) -> PyResult<()> {
        if let Some(context) = &self.context {
            self.import_options = ImportOptions::from_config(context.config.bind(self.py))?;
        }
        Ok(())
    }
}

/// Import a source file with the session's root and import mode, as test modules are.
#[pyfunction]
pub(crate) fn independent_import_path(
    py: Python<'_>,
    config: &Bound<'_, PyAny>,
    path: &Bound<'_, PyAny>,
) -> PyResult<Py<PyAny>> {
    let root = std::path::PathBuf::from(config.getattr("rootpath")?.str()?.to_str()?);
    let options = ImportOptions::from_config(config)?;
    let path = std::path::PathBuf::from(path.str()?.to_str()?);
    load_module(py, &path, &root, options, ImportPurpose::Doctest)
}

/// Apply `python_functions` or `python_classes` naming, as `PyCollector` filters do.
#[pyfunction]
pub(crate) fn independent_matches_python_name(name: &str, patterns: Vec<String>) -> PyResult<bool> {
    vfy_core::independent_collection::matches_python_name(name, patterns)
        .map_err(crate::IndependentUsageError::new_err)
}
