//! The extensible pytest pretty-printer protocol used by assertion diffs.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

fn write(stream: &Bound<'_, PyAny>, text: &str) -> PyResult<()> {
    stream.call_method1("write", (text,))?;
    Ok(())
}

fn display(value: &Bound<'_, PyAny>) -> PyResult<String> {
    value.repr()?.extract()
}

#[pyfunction]
pub(crate) fn independent_pretty_format(
    printer: &Bound<'_, PyAny>,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    allowance: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    let py = value.py();
    let id = value.as_ptr() as usize;
    if context.contains(id)? {
        return write(
            stream,
            &format!("<Recursion on {} with id={id}>", value.get_type().name()?),
        );
    }
    let dispatch = printer.getattr("_dispatch")?;
    let handler = dispatch.call_method1("get", (value.get_type().getattr("__repr__")?,))?;
    if !handler.is_none() {
        context.add(id)?;
        handler.call1((
            printer,
            value,
            stream,
            indent,
            allowance,
            context,
            level + 1,
        ))?;
        context.call_method1("remove", (id,))?;
        return Ok(());
    }
    let dataclasses = py.import("dataclasses")?;
    if dataclasses
        .call_method1("is_dataclass", (value,))?
        .is_truthy()?
        && !value.is_instance(&py.import("builtins")?.getattr("type")?)?
        && value
            .getattr("__dataclass_params__")?
            .getattr("repr")?
            .is_truthy()?
    {
        let repr = value.getattr("__repr__")?;
        if let Some(inner) = repr.getattr_opt("__wrapped__")?
            && inner
                .getattr("__qualname__")?
                .extract::<String>()?
                .contains("__create_fn__")
        {
            context.add(id)?;
            namespace(printer, value, stream, indent, context, level + 1, true)?;
            context.call_method1("remove", (id,))?;
            return Ok(());
        }
    }
    let rendered = printer
        .call_method1("_repr", (value, context, level))?
        .extract::<String>()?;
    write(stream, &rendered)
}

fn nested(
    printer: &Bound<'_, PyAny>,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    allowance: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    // Calling the method honors subclasses overriding pytest's formatting protocol.
    printer.call_method1(
        "_format",
        (value, stream, indent, allowance, context, level),
    )?;
    Ok(())
}

fn items(
    printer: &Bound<'_, PyAny>,
    values: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    let child = indent + printer.getattr("_indent_per_level")?.extract::<usize>()?;
    let mut any = false;
    for value in values.try_iter()? {
        any = true;
        write(stream, &format!("\n{}", " ".repeat(child)))?;
        nested(printer, &value?, stream, child, 1, context, level)?;
        write(stream, ",")?;
    }
    if any {
        write(stream, &format!("\n{}", " ".repeat(indent)))?;
    }
    Ok(())
}

fn mapping(
    printer: &Bound<'_, PyAny>,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    let child = indent + printer.getattr("_indent_per_level")?.extract::<usize>()?;
    let mut any = false;
    for pair in value.call_method0("items")?.try_iter()? {
        let pair = pair?;
        let key = pair.get_item(0)?;
        let entry = pair.get_item(1)?;
        any = true;
        write(stream, &format!("\n{}", " ".repeat(child)))?;
        let rendered = printer
            .call_method1("_repr", (&key, context, level))?
            .extract::<String>()?;
        write(stream, &rendered)?;
        write(stream, ": ")?;
        nested(printer, &entry, stream, child, 1, context, level)?;
        write(stream, ",")?;
    }
    if any {
        write(stream, &format!("\n{}", " ".repeat(indent)))?;
    }
    Ok(())
}

fn namespace(
    printer: &Bound<'_, PyAny>,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    context: &Bound<'_, PySet>,
    level: usize,
    dataclass: bool,
) -> PyResult<()> {
    let py = value.py();
    let cls = if dataclass
        || !value.is_exact_instance(&py.import("types")?.getattr("SimpleNamespace")?)
    {
        value.get_type().name()?.to_string()
    } else {
        "namespace".to_owned()
    };
    write(stream, &format!("{cls}("))?;
    let pairs = PyList::empty(py);
    if dataclass {
        for f in py
            .import("dataclasses")?
            .call_method1("fields", (value,))?
            .try_iter()?
        {
            let f = f?;
            if f.getattr("repr")?.is_truthy()? {
                let name = f.getattr("name")?;
                pairs.append((&name, value.getattr(name.extract::<String>()?)?))?;
            }
        }
    } else {
        for pair in value
            .getattr("__dict__")?
            .call_method0("items")?
            .try_iter()?
        {
            pairs.append(pair?)?;
        }
    }
    let child = indent + printer.getattr("_indent_per_level")?.extract::<usize>()?;
    for pair in pairs.iter() {
        let key: String = pair.get_item(0)?.extract()?;
        let entry = pair.get_item(1)?;
        write(stream, &format!("\n{}{key}=", " ".repeat(child)))?;
        if context.contains(entry.as_ptr() as usize)? {
            write(stream, "...")?;
        } else {
            nested(
                printer,
                &entry,
                stream,
                child + key.chars().count() + 1,
                1,
                context,
                level,
            )?;
        }
        write(stream, ",")?;
    }
    if !pairs.is_empty() {
        write(stream, &format!("\n{}", " ".repeat(indent)))?;
    }
    write(stream, ")")
}

fn mapping_builtin(
    printer: &Bound<'_, PyAny>,
    kind: &str,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    let py = value.py();
    if kind == "ordered_dict" && value.is_empty()? {
        return write(stream, &display(value)?);
    }
    if kind == "ordered_dict" {
        write(stream, &format!("{}(", value.get_type().name()?))?;
    }
    if kind == "default_dict" {
        let factory = printer
            .call_method1("_repr", (value.getattr("default_factory")?, context, level))?
            .extract::<String>()?;
        write(stream, &format!("{}({factory}, ", value.get_type().name()?))?;
    }
    if kind == "counter" {
        write(stream, &format!("{}(", value.get_type().name()?))?;
        if value.is_empty()? {
            return write(stream, ")");
        }
    }
    write(stream, "{")?;
    if kind == "counter" {
        let pairs = value.call_method0("most_common")?;
        let dict = PyDict::new(py);
        for pair in pairs.try_iter()? {
            let pair = pair?;
            dict.set_item(pair.get_item(0)?, pair.get_item(1)?)?;
        }
        mapping(printer, dict.as_any(), stream, indent, context, level)?;
    } else {
        mapping(printer, value, stream, indent, context, level)?;
    }
    write(stream, "}")?;
    if kind != "dict" {
        write(stream, ")")?;
    }
    Ok(())
}

fn sequence_builtin(
    printer: &Bound<'_, PyAny>,
    kind: &str,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    let py = value.py();
    if kind == "set" && value.is_empty()? {
        return write(stream, &display(value)?);
    }
    let mut close = "]".to_owned();
    let mut values = value.clone();
    match kind {
        "tuple" => {
            write(stream, "(")?;
            close = ")".into();
        }
        "set" => {
            let plain_set = value.is_exact_instance(&py.import("builtins")?.getattr("set")?);
            if plain_set {
                write(stream, "{")?;
                close = "}".into();
            } else {
                write(stream, &format!("{}({{", value.get_type().name()?))?;
                close = "})".into();
            }
            let kwargs = PyDict::new(py);
            kwargs.set_item("key", py.import("pprint")?.getattr("_safe_key")?)?;
            values = py
                .import("builtins")?
                .getattr("sorted")?
                .call((value,), Some(&kwargs))?;
        }
        "chain_map" => {
            values = value.getattr("maps")?;
            if values.len()? == 1 && values.get_item(0)?.is_empty()? {
                return write(stream, &display(value)?);
            }
            write(stream, &format!("{}(", value.get_type().name()?))?;
            close = ")".into();
        }
        "deque" => {
            write(stream, &format!("{}(", value.get_type().name()?))?;
            let maxlen = value.getattr("maxlen")?;
            if !maxlen.is_none() {
                write(stream, &format!("maxlen={}, ", maxlen.str()?))?;
            }
            write(stream, "[")?;
            close = "])".into();
        }
        _ => write(stream, "[")?,
    }
    items(printer, &values, stream, indent, context, level)?;
    write(stream, &close)?;
    Ok(())
}

#[pyfunction]
#[expect(
    clippy::too_many_arguments,
    reason = "the adapter forwards pytest’s six-argument dispatch protocol and its formatter kind"
)]
pub(crate) fn independent_pretty_builtin(
    printer: &Bound<'_, PyAny>,
    kind: &str,
    value: &Bound<'_, PyAny>,
    stream: &Bound<'_, PyAny>,
    indent: usize,
    allowance: usize,
    context: &Bound<'_, PySet>,
    level: usize,
) -> PyResult<()> {
    let py = value.py();
    match kind {
        "str" | "bytes" | "bytearray" => {
            let method = py
                .import("pprint")?
                .getattr("PrettyPrinter")?
                .getattr(format!("_pprint_{kind}"))?;
            method.call1((printer, value, stream, indent, allowance, context, level))?;
        }
        "dict" | "ordered_dict" | "default_dict" | "counter" => {
            mapping_builtin(printer, kind, value, stream, indent, context, level)?;
        }
        "list" | "tuple" | "set" | "chain_map" | "deque" => {
            sequence_builtin(printer, kind, value, stream, indent, context, level)?;
        }
        "mappingproxy" => {
            write(stream, "mappingproxy(")?;
            nested(
                printer,
                &value.call_method0("copy")?,
                stream,
                indent,
                allowance,
                context,
                level,
            )?;
            write(stream, ")")?;
        }
        "simplenamespace" => namespace(printer, value, stream, indent, context, level, false)?,
        "user_dict" | "user_list" | "user_string" => {
            nested(
                printer,
                &value.getattr("data")?,
                stream,
                indent,
                allowance,
                context,
                level.saturating_sub(1),
            )?;
        }
        _ => {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "unknown pretty formatter {kind}"
            )));
        }
    }
    Ok(())
}
