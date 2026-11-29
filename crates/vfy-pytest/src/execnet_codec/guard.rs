//! Live execnet attributes that a native decoder reads through Python's object protocol.

use pyo3::exceptions::PyKeyError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

#[pyfunction]
pub(crate) fn execnet_decoder_transport_matches<'py>(
    unserializer: &Bound<'py, PyAny>,
    helpers: &Bound<'py, PyTuple>,
    load_defaults: &Bound<'py, PyAny>,
    functions: &Bound<'py, PyTuple>,
    namespace: &Bound<'py, PyAny>,
    builtin_namespace: &Bound<'py, PyDict>,
    constructors: &Bound<'py, PyTuple>,
) -> PyResult<bool> {
    let py = unserializer.py();
    for helper in helpers.iter_borrowed() {
        let helper = helper.cast::<PyTuple>()?;
        let name = helper.get_borrowed_item(0)?.cast::<PyString>()?;
        let expected = helper.get_borrowed_item(1)?;
        if unserializer
            .getattr_opt(name)?
            .is_none_or(|current| !current.is(expected))
        {
            return Ok(false);
        }
    }
    if !unserializer
        .getattr(intern!(py, "load"))?
        .getattr(intern!(py, "__defaults__"))?
        .is(load_defaults)
    {
        return Ok(false);
    }
    // Ordinary descriptor access preserves CPython's audit event and the
    // effects of callbacks on lookups that follow it.
    let code_name = intern!(py, "__code__");
    for function in functions.iter_borrowed() {
        let function = function.cast::<PyTuple>()?;
        let expected = function.get_borrowed_item(1)?;
        if !function
            .get_borrowed_item(0)?
            .getattr(code_name)?
            .is(expected)
        {
            return Ok(false);
        }
    }
    let exact_dict = namespace.cast_exact::<PyDict>().ok();
    for constructor in constructors.iter_borrowed() {
        let constructor = constructor.cast::<PyTuple>()?;
        let name = constructor.get_borrowed_item(0)?.cast::<PyString>()?;
        let expected = constructor.get_borrowed_item(1)?;
        let default = || {
            builtin_namespace
                .get_item(name)?
                .ok_or_else(|| PyKeyError::new_err(name.to_owned().unbind()))
        };
        let current = if let Some(namespace) = exact_dict {
            // Python evaluates the default even if the global is present.
            let default = default()?;
            namespace.get_item(name)?.unwrap_or(default)
        } else {
            let get = namespace.getattr(intern!(py, "get"))?;
            get.call1((name, default()?))?
        };
        if !current.is(expected) {
            return Ok(false);
        }
    }
    Ok(true)
}
