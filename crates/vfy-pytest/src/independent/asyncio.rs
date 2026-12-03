//! Async discovery and scoped runner requirements share the native fixture plan.
use super::lifecycle::Context;
use super::parameters::ParameterRow;
use super::plugins::ASYNCIO_PLUGIN;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyCFunction, PyDict, PyFunction, PyList, PyTuple};
use vfy_core::test_plan::FixtureExecution;
use vfy_core::{AsyncioLoopScope, AsyncioMode, FixtureScope};

const CO_GENERATOR: u32 = 0x20;
const CO_COROUTINE: u32 = 0x80;
const CO_ASYNC_GENERATOR: u32 = 0x200;

#[cfg(test)]
mod tests;

pub(super) mod factories;

pub(super) fn enabled(context: Option<&Context>, py: Python<'_>) -> PyResult<bool> {
    context.map_or(Ok(false), |context| {
        let enabled = context
            .registry
            .bind(py)
            .try_borrow()?
            .has_plugin(ASYNCIO_PLUGIN);
        Ok(enabled)
    })
}

fn optional(value: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    if value.is_none() {
        return Ok(None);
    }
    let value = value.extract::<String>()?;
    Ok((!value.is_empty()).then_some(value))
}

pub(super) fn mode(context: &Context, py: Python<'_>) -> PyResult<AsyncioMode> {
    let config = context.config.bind(py);
    let option = config.call_method1(
        pyo3::intern!(py, "getoption"),
        (pyo3::intern!(py, "asyncio_mode"),),
    )?;
    let value = if option.is_none() {
        config.call_method1(
            pyo3::intern!(py, "getini"),
            (pyo3::intern!(py, "asyncio_mode"),),
        )?
    } else {
        option
    };
    AsyncioMode::parse(&value.extract::<String>()?).map_err(crate::IndependentUsageError::new_err)
}

pub(super) fn fixture_scope(
    context: Option<&Context>,
    callable: &Bound<'_, PyAny>,
    scope: FixtureScope,
) -> PyResult<Option<AsyncioLoopScope>> {
    let py = callable.py();
    if !enabled(context, py)? {
        return Ok(None);
    }
    let Some(context) = context else {
        return Ok(None);
    };
    let explicit = callable
        .getattr_opt(pyo3::intern!(py, "_force_asyncio_fixture"))?
        .map(|value| value.is_truthy())
        .transpose()?
        .unwrap_or(false);
    if !explicit && mode(context, py)? == AsyncioMode::Strict {
        return Ok(None);
    }
    if !explicit {
        let inspect = py.import("inspect")?;
        if !inspect
            .call_method1("iscoroutinefunction", (callable,))?
            .is_truthy()?
            && !inspect
                .call_method1("isasyncgenfunction", (callable,))?
                .is_truthy()?
        {
            return Ok(None);
        }
    }
    let selected = callable
        .getattr_opt("_loop_scope")?
        .map(|value| optional(&value))
        .transpose()?
        .flatten();
    let configured = optional(&context.config.bind(py).call_method1(
        pyo3::intern!(py, "getini"),
        ("asyncio_default_fixture_loop_scope",),
    )?)?;
    vfy_core::plan_asyncio_loop_scope(selected.as_deref(), configured.as_deref(), scope.as_str())
        .map(Some)
        .map_err(PyValueError::new_err)
}

fn asyncio_marker<'py>(marks: &Bound<'py, PyList>) -> PyResult<Option<Bound<'py, PyAny>>> {
    let name = pyo3::intern!(marks.py(), "name");
    for mark in marks.iter() {
        if mark.getattr(name)?.extract::<&str>()? == "asyncio" {
            return Ok(Some(mark));
        }
    }
    Ok(None)
}

pub(super) fn test_scope(
    context: Option<&Context>,
    py: Python<'_>,
    marks: &Bound<'_, PyList>,
) -> PyResult<Option<AsyncioLoopScope>> {
    if !enabled(context, py)? {
        return Ok(None);
    }
    let Some(context) = context else {
        return Ok(None);
    };
    let marker = asyncio_marker(marks)?;
    if marker.is_none() && mode(context, py)? == AsyncioMode::Strict {
        return Ok(None);
    }
    let explicit = if let Some(marker) = marker {
        let kwargs = marker.getattr("kwargs")?.cast_into::<PyDict>()?;
        marker_scope_value(&kwargs)?
            .map(|value| optional(&value))
            .transpose()?
            .flatten()
    } else {
        None
    };
    let configured = optional(&context.config.bind(py).call_method1(
        pyo3::intern!(py, "getini"),
        ("asyncio_default_test_loop_scope",),
    )?)?;
    vfy_core::plan_asyncio_loop_scope(explicit.as_deref(), configured.as_deref(), "function")
        .map(Some)
        .map_err(PyValueError::new_err)
}

fn marker_scope_value<'py>(options: &Bound<'py, PyDict>) -> PyResult<Option<Bound<'py, PyAny>>> {
    if let Some(scope) = options.get_item("loop_scope")?
        && scope.is_truthy()?
    {
        return Ok(Some(scope));
    }
    options.get_item("scope")
}

pub(super) fn runner_name(scope: AsyncioLoopScope) -> String {
    format!("_{}_scoped_runner", scope.as_str())
}

pub(super) fn live_test_scope(
    context: Option<&Context>,
    py: Python<'_>,
    item: &Bound<'_, PyAny>,
) -> PyResult<Option<AsyncioLoopScope>> {
    let marker = item.call_method1("get_closest_marker", ("asyncio",))?;
    let live = PyList::empty(py);
    if !marker.is_none() {
        live.append(marker)?;
    }
    test_scope(context, py, &live)
}

pub(super) fn unhandled_test(py: Python<'_>) -> PyResult<()> {
    let kwargs = PyDict::new(py);
    kwargs.set_item("pytrace", false)?;
    py.import("vfy.independent.facade")?.getattr("fail")?.call((
        "async def functions are not natively supported.\nYou need to install a suitable plugin for your async framework, for example:\n  - anyio\n  - pytest-asyncio\n  - pytest-tornasync\n  - pytest-trio\n  - pytest-twisted",
    ), Some(&kwargs))?;
    Ok(())
}

pub(super) fn warn_marked_sync_test(context: &Context, item: &Bound<'_, PyAny>) -> PyResult<()> {
    let py = item.py();
    if enabled(Some(context), py)?
        && !item
            .call_method1(pyo3::intern!(py, "get_closest_marker"), ("asyncio",))?
            .is_none()
    {
        let message = format!(
            "The test {item} is marked with '@pytest.mark.asyncio' but it is not an async function. \
             Please remove the asyncio mark. If the test is not marked explicitly, \
             check for global marks applied via 'pytestmark'."
        );
        let warning = py
            .import("pytest")?
            .getattr("PytestWarning")?
            .call1((message,))?;
        item.call_method1("warn", (warning,))?;
    }
    Ok(())
}

pub(super) fn warn_event_loop_policy(
    context: &Context,
    definition: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = definition.py();
    if !enabled(Some(context), py)? {
        return Ok(());
    }
    let function = definition.getattr(pyo3::intern!(py, "func"))?;
    let provider = function.getattr_opt(pyo3::intern!(py, "__module__"))?;
    if provider.is_some_and(|name| {
        name.extract::<&str>()
            .is_ok_and(|name| name == "vfy.independent.asyncio_support")
    }) {
        return Ok(());
    }
    let warning = py.import("pytest")?.getattr("PytestDeprecationWarning")?.call1((
        "Overriding the \"event_loop_policy\" fixture is deprecated and will be removed in a future version of pytest-asyncio. Use the \"pytest_asyncio_loop_factories\" hook to customize event loop creation.",
    ))?;
    py.import("warnings")?.call_method1("warn", (warning,))?;
    Ok(())
}

pub(super) fn classify(callable: &Bound<'_, PyAny>) -> PyResult<FixtureExecution> {
    let py = callable.py();
    if callable.is_exact_instance_of::<PyCFunction>() {
        // Exact builtin functions cannot carry a Python code object or coroutine marker.
        return Ok(FixtureExecution::Callable);
    }
    if callable.is_exact_instance_of::<PyFunction>() {
        return classify_function(callable, callable);
    }
    if crate::hooks::nativeop::bound_method_type(py)
        .is_some_and(|method_type| callable.get_type().is(method_type))
    {
        let function = callable.getattr(pyo3::intern!(py, "__func__"))?;
        if function.is_exact_instance_of::<PyFunction>() {
            return classify_function(&function, callable);
        }
    }
    let inspect = callable.py().import("inspect")?;
    for (predicate, kind) in [
        ("iscoroutinefunction", FixtureExecution::AsyncCoroutine),
        ("isasyncgenfunction", FixtureExecution::AsyncGenerator),
        ("isgeneratorfunction", FixtureExecution::Generator),
    ] {
        if inspect.call_method1(predicate, (callable,))?.is_truthy()? {
            return Ok(kind);
        }
    }
    Ok(FixtureExecution::Callable)
}

pub(super) fn hypothesis_handle<'py>(
    callable: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let py = callable.py();
    let Some(flag) =
        crate::module_cache::optional_attr(callable, pyo3::intern!(py, "is_hypothesis_test"))?
    else {
        return Ok(None);
    };
    if !flag.is_truthy()? {
        return Ok(None);
    }
    let Some(handle) =
        crate::module_cache::optional_attr(callable, pyo3::intern!(py, "hypothesis"))?
    else {
        return Ok(None);
    };
    if !handle.is_truthy()? {
        return Ok(None);
    }
    let inner = handle.getattr(pyo3::intern!(py, "inner_test"))?;
    Ok((classify(&inner)? == FixtureExecution::AsyncCoroutine).then_some(handle))
}

fn test_supports_asyncio(callable: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(matches!(
        classify(callable)?,
        FixtureExecution::AsyncCoroutine | FixtureExecution::AsyncGenerator
    ) || hypothesis_handle(callable)?.is_some())
}

fn classify_function(
    function: &Bound<'_, PyAny>,
    callable: &Bound<'_, PyAny>,
) -> PyResult<FixtureExecution> {
    let py = callable.py();
    // The live function owns its code and marker even when called as a method.
    let flags = function
        .getattr(pyo3::intern!(py, "__code__"))?
        .getattr(pyo3::intern!(py, "co_flags"))?
        .extract::<u32>()?;
    if flags & CO_COROUTINE != 0 {
        return Ok(FixtureExecution::AsyncCoroutine);
    }
    if crate::module_cache::optional_attr(function, pyo3::intern!(py, "_is_coroutine_marker"))?
        .is_some()
        && py
            .import("inspect")?
            .call_method1("iscoroutinefunction", (callable,))?
            .is_truthy()?
    {
        return Ok(FixtureExecution::AsyncCoroutine);
    }
    Ok(if flags & CO_ASYNC_GENERATOR != 0 {
        FixtureExecution::AsyncGenerator
    } else if flags & CO_GENERATOR != 0 {
        FixtureExecution::Generator
    } else {
        FixtureExecution::Callable
    })
}

pub(super) fn fixture_plan(
    context: Option<&Context>,
    callable: &Bound<'_, PyAny>,
    scope: FixtureScope,
) -> PyResult<(FixtureExecution, Option<AsyncioLoopScope>)> {
    let execution = classify(callable)?;
    let explicitly_async = callable
        .getattr_opt(pyo3::intern!(callable.py(), "_force_asyncio_fixture"))?
        .map(|value| value.is_truthy())
        .transpose()?
        .unwrap_or(false);
    let asynchronous = matches!(
        execution,
        FixtureExecution::AsyncCoroutine | FixtureExecution::AsyncGenerator
    );
    let loop_scope = if explicitly_async || asynchronous {
        fixture_scope(context, callable, scope)?
    } else {
        None
    };
    let execution = if asynchronous && loop_scope.is_none() && enabled(context, callable.py())? {
        FixtureExecution::UnsupportedAsync
    } else {
        execution
    };
    Ok((execution, loop_scope))
}

pub(super) fn test_requirement(
    context: Option<&Context>,
    callable: &Bound<'_, PyAny>,
    marks: &Bound<'_, PyList>,
) -> PyResult<Option<AsyncioLoopScope>> {
    if !enabled(context, callable.py())? {
        return Ok(None);
    }
    if test_supports_asyncio(callable)? {
        test_scope(context, callable.py(), marks)
    } else {
        Ok(None)
    }
}

pub(super) fn mark_async_generator(
    callable: &Bound<'_, PyAny>,
    name: &str,
    scope: Option<AsyncioLoopScope>,
    marks: &Bound<'_, PyList>,
    own_mark_count: usize,
) -> PyResult<usize> {
    if scope.is_none() || classify(callable)? != FixtureExecution::AsyncGenerator {
        return Ok(0);
    }
    let py = callable.py();
    let message = format!(
        "Tests based on asynchronous generators are not supported. {} will be ignored.",
        name.rsplit("::").next().unwrap_or(name)
    );
    let facade = py.import("vfy.independent.facade")?;
    py.import("warnings")?.call_method1(
        "warn",
        (&message, facade.getattr("PytestCollectionWarning")?),
    )?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("run", false)?;
    kwargs.set_item("reason", message)?;
    let mark = facade
        .getattr("MarkDecorator")?
        .call1(("xfail", PyTuple::empty(py), kwargs))?;
    marks.insert(own_mark_count, mark)?;
    Ok(1)
}

impl super::Collector<'_> {
    pub(super) fn asyncio_test_plan(
        &self,
        callable: &Bound<'_, PyAny>,
        name: &str,
        marks: &Bound<'_, PyList>,
        own_mark_count: usize,
    ) -> PyResult<(Option<AsyncioLoopScope>, usize)> {
        let scope = test_requirement(self.context.as_ref(), callable, marks)?;
        let mut own_mark_count = own_mark_count;
        if scope.is_some() && asyncio_marker(marks)?.is_none() {
            let py = callable.py();
            let asyncio = py.import("pytest")?.getattr("mark")?.getattr("asyncio")?;
            marks.insert(own_mark_count, asyncio)?;
            own_mark_count += 1;
        }
        let added = mark_async_generator(callable, name, scope, marks, own_mark_count)?;
        Ok((scope, own_mark_count + added))
    }

    pub(super) fn asyncio_roots(
        &self,
        callable: &Bound<'_, PyAny>,
        marks: &Bound<'_, PyList>,
        rows: &[ParameterRow],
        function_mark_count: usize,
        roots: &mut Vec<String>,
    ) -> PyResult<()> {
        if !enabled(self.context.as_ref(), callable.py())? {
            return Ok(());
        }
        if !test_supports_asyncio(callable)? {
            return Ok(());
        }
        for row in rows {
            let planning_marks = PyList::new(callable.py(), marks.iter())?;
            for (offset, mark) in row.marks.iter().enumerate() {
                planning_marks.insert(function_mark_count + offset, mark.bind(callable.py()))?;
            }
            if let Some(scope) = test_scope(self.context.as_ref(), callable.py(), &planning_marks)?
            {
                let name = runner_name(scope);
                if !roots.contains(&name) {
                    roots.push(name);
                }
            }
        }
        Ok(())
    }
}
