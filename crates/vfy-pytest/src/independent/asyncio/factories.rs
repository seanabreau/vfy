//! Expand the pytest-asyncio loop-factory hook into native parameter rows.

use super::test_requirement;
use crate::independent::lifecycle::Context;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
use vfy_core::AsyncioLoopScope;

fn fail(py: Python<'_>, message: String) -> PyResult<()> {
    let kwargs = PyDict::new(py);
    kwargs.set_item("pytrace", false)?;
    py.import("vfy.independent.facade")?
        .getattr("fail")?
        .call((message,), Some(&kwargs))?;
    Ok(())
}

fn selection(item: &Bound<'_, PyAny>, marker: &Bound<'_, PyAny>) -> PyResult<Option<Vec<String>>> {
    let py = item.py();
    let options = marker.getattr("kwargs")?.cast_into::<PyDict>()?;
    let Some(requested) = options
        .get_item("loop_factories")?
        .filter(|value| !value.is_none())
    else {
        return Ok(None);
    };
    let invalid = || -> PyResult<String> {
        Ok(format!(
            "{}: mark.asyncio 'loop_factories' must be a non-empty sequence of strings.",
            item.getattr("nodeid")?.str()?
        ))
    };
    let sequence = py.import("collections.abc")?.getattr("Sequence")?;
    if requested.is_instance_of::<PyString>() || !requested.is_instance(&sequence)? {
        fail(py, invalid()?)?;
        return Ok(None);
    }
    let mut names = Vec::new();
    for value in requested.try_iter()? {
        let value = value?;
        if !value.is_instance_of::<PyString>() {
            fail(py, invalid()?)?;
            return Ok(None);
        }
        let name = value.extract::<String>()?;
        if name.is_empty() {
            fail(py, invalid()?)?;
            return Ok(None);
        }
        names.push(name);
    }
    if names.is_empty() {
        fail(py, invalid()?)?;
        return Ok(None);
    }
    Ok(Some(names))
}

fn catalog<'py>(
    context: &Context,
    item: &Bound<'py, PyAny>,
    selection: Option<&[String]>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = item.py();
    let hook = item
        .getattr("ihook")?
        .getattr("pytest_asyncio_loop_factories")?;
    if hook.call_method0("get_hookimpls")?.is_empty()? {
        if selection.is_some() {
            fail(
                py,
                format!(
                    "{}: mark.asyncio 'loop_factories' requires at least one pytest_asyncio_loop_factories hook implementation.",
                    item.getattr("nodeid")?.str()?
                ),
            )?;
        }
        return Ok(None);
    }
    let arguments = PyDict::new(py);
    arguments.set_item("config", context.config.bind(py))?;
    arguments.set_item("item", item)?;
    let result = hook.call((), Some(&arguments))?;
    let invalid = || {
        crate::IndependentUsageError::new_err(
            "pytest_asyncio_loop_factories must return a non-empty mapping of factory names to callables.",
        )
    };
    let mapping = py.import("collections.abc")?.getattr("Mapping")?;
    if !result.is_instance(&mapping)? {
        return Err(invalid());
    }
    let catalog = py
        .import("builtins")?
        .getattr("dict")?
        .call1((result,))?
        .cast_into::<PyDict>()?;
    if catalog.is_empty() {
        return Err(invalid());
    }
    for (name, factory) in catalog.iter() {
        if !name.is_instance_of::<PyString>()
            || name.extract::<String>()?.is_empty()
            || !factory.is_callable()
        {
            return Err(invalid());
        }
    }
    Ok(Some(catalog))
}

fn parametrize(
    metafunc: &Bound<'_, PyAny>,
    catalog: &Bound<'_, PyDict>,
    selected: Option<Vec<String>>,
    scope: AsyncioLoopScope,
) -> PyResult<()> {
    let py = metafunc.py();
    let available = catalog
        .keys()
        .iter()
        .map(|name| name.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    let names = selected.unwrap_or_else(|| available.clone());
    let facade = py.import("vfy.independent.facade")?;
    let values = PyList::empty(py);
    for name in &names {
        if let Some(factory) = catalog.get_item(name)? {
            values.append(factory)?;
        } else {
            let kwargs = PyDict::new(py);
            kwargs.set_item(
                "reason",
                format!(
                    "Loop factory {} is not available. Available factories: {}.",
                    PyString::new(py, name).repr()?,
                    available.join(", ")
                ),
            )?;
            let mark = facade
                .getattr("mark")?
                .getattr("skip")?
                .call((), Some(&kwargs))?;
            let kwargs = PyDict::new(py);
            kwargs.set_item("marks", mark)?;
            values.append(facade.getattr("param")?.call((py.None(),), Some(&kwargs))?)?;
        }
    }
    metafunc
        .getattr("fixturenames")?
        .call_method1("append", ("_asyncio_loop_factory",))?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("indirect", true)?;
    kwargs.set_item("scope", scope.as_str())?;
    if names.len() == 1 {
        kwargs.set_item("ids", PyTuple::new(py, [facade.getattr("HIDDEN_PARAM")?])?)?;
    } else {
        kwargs.set_item("ids", PyTuple::new(py, &names)?)?;
    }
    metafunc.call_method(
        "parametrize",
        ("_asyncio_loop_factory", values),
        Some(&kwargs),
    )?;
    Ok(())
}

pub(in crate::independent) fn generate(
    context: &Context,
    callable: &Bound<'_, PyAny>,
    marks: &Bound<'_, PyList>,
    item: &Bound<'_, PyAny>,
    metafunc: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = callable.py();
    let has_hook = context
        .registry
        .bind(py)
        .borrow()
        .has_implementations(py, "pytest_asyncio_loop_factories");
    if !has_hook {
        let mut explicit = false;
        for mark in marks.iter() {
            if mark.getattr("name")?.extract::<String>()? == "asyncio"
                && mark.getattr("kwargs")?.contains("loop_factories")?
            {
                explicit = true;
                break;
            }
        }
        if !explicit {
            return Ok(());
        }
    }
    let Some(scope) = test_requirement(Some(context), callable, marks)? else {
        return Ok(());
    };
    let mut marker = item.call_method1("get_closest_marker", ("asyncio",))?;
    if marker.is_none() {
        item.call_method1("add_marker", ("asyncio",))?;
        marker = item.call_method1("get_closest_marker", ("asyncio",))?;
    }
    let selected = selection(item, &marker)?;
    if let Some(catalog) = catalog(context, item, selected.as_deref())? {
        parametrize(metafunc, &catalog, selected, scope)?;
    }
    Ok(())
}
