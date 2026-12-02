//! Exhaustive exception-group matching with pytest's ordered greedy pairing.

use super::{Options, format, options};
use pyo3::exceptions::{PyBaseException, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple, PyType};
use pyo3::{PyTraverseError, PyVisit};
use std::fmt::Write as _;
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, Ordering};

struct GroupOptions {
    common: Options,
    expected: Py<PyTuple>,
    allow_unwrapped: bool,
    flatten: bool,
    base: bool,
}
impl GroupOptions {
    fn clone_ref(&self, py: Python<'_>) -> Self {
        Self {
            common: self.common.clone_ref(py),
            expected: self.expected.clone_ref(py),
            allow_unwrapped: self.allow_unwrapped,
            flatten: self.flatten,
            base: self.base,
        }
    }
}

#[pyclass(frozen, module = "vfy._native._pytest")]
pub(crate) struct NativeRaisesGroupMatcher {
    options: Mutex<Option<GroupOptions>>,
    reason: Mutex<Option<String>>,
    nested: AtomicBool,
}

fn name(value: &Bound<'_, PyAny>) -> PyResult<String> {
    if value.is_instance_of::<PyType>() {
        value.getattr("__name__")?.extract()
    } else {
        value.repr()?.extract()
    }
}
fn is_group(py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<bool> {
    value.is_instance(&py.import("builtins")?.getattr("BaseExceptionGroup")?)
}
fn compare(
    py: Python<'_>,
    expected: &Bound<'_, PyAny>,
    actual: &Bound<'_, PyAny>,
) -> PyResult<Option<String>> {
    if expected.is_instance_of::<PyType>() {
        if actual.is_instance(expected)? {
            return Ok(None);
        }
        let actual_name: String = actual.get_type().getattr("__name__")?.extract()?;
        let expected_name = name(expected)?;
        if is_group(py, actual)?
            && !expected
                .cast::<PyType>()?
                .is_subclass(&py.import("builtins")?.getattr("BaseExceptionGroup")?)?
        {
            return Ok(Some(format!(
                "Unexpected nested `{actual_name}()`, expected `{expected_name}`"
            )));
        }
        return Ok(Some(format!(
            "`{actual_name}()` is not an instance of `{expected_name}`"
        )));
    }
    if expected.call_method1("matches", (actual,))?.is_truthy()? {
        return Ok(None);
    }
    let reason: String = expected.getattr("fail_reason")?.extract()?;
    let description = name(expected)?;
    if reason.starts_with('\n') {
        Ok(Some(format!("\n{description}: {}", indent(&reason, "  "))))
    } else {
        Ok(Some(format!("{description}: {reason}")))
    }
}
fn indent(text: &str, prefix: &str) -> String {
    text.split_inclusive('\n')
        .map(|line| {
            if line.trim().is_empty() {
                line.to_owned()
            } else {
                format!("{prefix}{line}")
            }
        })
        .collect()
}
fn flatten<'py>(
    py: Python<'py>,
    values: &Bound<'py, PyAny>,
    out: &mut Vec<Bound<'py, PyAny>>,
) -> PyResult<()> {
    let mut pending = values.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    pending.reverse();
    while let Some(item) = pending.pop() {
        if is_group(py, &item)? {
            let mut children = item
                .getattr("exceptions")?
                .try_iter()?
                .collect::<PyResult<Vec<_>>>()?;
            children.reverse();
            pending.extend(children);
        } else {
            out.push(item);
        }
    }
    Ok(())
}

fn group_children<'py>(
    py: Python<'py>,
    exceptions: &Bound<'py, PyAny>,
    should_flatten: bool,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    if !should_flatten {
        return exceptions.try_iter()?.collect();
    }
    let mut actual = Vec::new();
    flatten(py, exceptions, &mut actual)?;
    Ok(actual)
}

#[derive(Clone)]
enum PairResult {
    Unchecked,
    Matched,
    Failed(String),
}
impl From<Option<String>> for PairResult {
    fn from(reason: Option<String>) -> Self {
        match reason {
            Some(reason) => Self::Failed(reason),
            None => Self::Matched,
        }
    }
}

// Diagnostic-only existence check; the public result remains the greedy match.
fn possible(table: &[Vec<PairResult>], columns: usize) -> bool {
    let mut assigned: Vec<Option<usize>> = vec![None; columns];
    for start in 0..table.len() {
        let mut queue = std::collections::VecDeque::from([start]);
        let mut seen_rows = vec![false; table.len()];
        let mut previous = vec![None; columns];
        seen_rows[start] = true;
        let mut free = None;
        while let Some(row) = queue.pop_front() {
            for col in 0..columns {
                if previous[col].is_some() || !matches!(table[row][col], PairResult::Matched) {
                    continue;
                }
                previous[col] = Some(row);
                if let Some(next) = assigned[col] {
                    if !seen_rows[next] {
                        seen_rows[next] = true;
                        queue.push_back(next);
                    }
                } else {
                    free = Some(col);
                    break;
                }
            }
            if free.is_some() {
                break;
            }
        }
        let Some(mut col) = free else {
            return false;
        };
        while let Some(row) = previous[col] {
            let old = assigned.iter().position(|item| *item == Some(row));
            assigned[col] = Some(row);
            if let Some(old_col) = old {
                col = old_col;
            } else {
                break;
            }
        }
    }
    true
}
fn pair(
    py: Python<'_>,
    expected: &Bound<'_, PyTuple>,
    actual: &[Bound<'_, PyAny>],
) -> PyResult<Option<String>> {
    let exp: Vec<_> = expected.iter().collect();
    let mut table = vec![vec![PairResult::Unchecked; actual.len()]; exp.len()];
    let mut remaining: Vec<usize> = (0..actual.len()).collect();
    let mut failed = Vec::new();
    let mut paired = vec![None; exp.len()];
    for (i, item) in exp.iter().enumerate() {
        let mut found = None;
        for &j in &remaining {
            let result = compare(py, item, &actual[j])?;
            let success = result.is_none();
            table[i][j] = result.into();
            if success {
                found = Some(j);
                break;
            }
        }
        if let Some(j) = found {
            remaining.retain(|&k| k != j);
            paired[i] = Some(j);
        } else {
            failed.push(i);
        }
    }
    if remaining.is_empty() && failed.is_empty() {
        return Ok(None);
    }
    if exp.len() == 1 && actual.len() == 1 {
        return Ok(match &table[0][0] {
            PairResult::Failed(reason) => Some(reason.clone()),
            _ => None,
        });
    }
    for (i, item) in exp.iter().enumerate() {
        for (j, value) in actual.iter().enumerate() {
            if matches!(table[i][j], PairResult::Unchecked) {
                table[i][j] = compare(py, item, value)?.into();
            }
        }
    }
    diagnostics(py, &exp, actual, &table, &remaining, &failed, &paired).map(Some)
}

fn diagnostics(
    py: Python<'_>,
    exp: &[Bound<'_, PyAny>],
    actual: &[Bound<'_, PyAny>],
    table: &[Vec<PairResult>],
    remaining: &[usize],
    failed: &[usize],
    paired: &[Option<usize>],
) -> PyResult<String> {
    let count = paired.iter().filter(|item| item.is_some()).count();
    let prefix = if count == 0 {
        String::new()
    } else {
        format!(
            "{count} matched exception{}. ",
            if count > 1 { "s" } else { "" }
        )
    };
    let no_actual = remaining
        .iter()
        .all(|&j| (0..exp.len()).all(|i| !matches!(table[i][j], PairResult::Matched)));
    let no_expected = failed
        .iter()
        .all(|&i| (0..actual.len()).all(|j| !matches!(table[i][j], PairResult::Matched)));
    if failed.is_empty() && no_actual {
        let list = PyList::new(py, remaining.iter().map(|&i| &actual[i]))?;
        return Ok(format!(
            "{prefix}Unexpected exception(s): {}",
            list.repr()?.to_str()?
        ));
    }
    if remaining.is_empty() && no_expected {
        let names = failed
            .iter()
            .map(|&i| name(&exp[i]))
            .collect::<PyResult<Vec<_>>>()?
            .join(", ");
        return Ok(format!(
            "{prefix}Too few exceptions raised, found no match for: [{names}]"
        ));
    }
    if remaining.len() == 1 && failed.len() == 1 && no_actual && no_expected {
        return Ok(format!(
            "{prefix}{}",
            match &table[failed[0]][remaining[0]] {
                PairResult::Failed(reason) => reason.as_str(),
                _ => "",
            }
        ));
    }
    let mut text = if count > 0 {
        format!("\n{prefix}")
    } else {
        String::new()
    };
    if remaining.is_empty() {
        text.push_str("\nToo few exceptions raised!");
    } else if failed.is_empty() {
        text.push_str("\nUnexpected exception(s)!");
    }
    if !failed.is_empty() {
        text.push_str("\nThe following expected exceptions did not find a match:");
    }
    for &i in failed {
        let _ = write!(text, "\n  {}", name(&exp[i])?);
        for (j, value) in actual.iter().enumerate() {
            if matches!(table[i][j], PairResult::Matched)
                && let Some(other) = paired.iter().position(|&v| v == Some(j))
            {
                let _ = write!(
                    text,
                    "\n    It matches `{}` which was paired with `{}`",
                    value.repr()?.to_str()?,
                    name(&exp[other])?
                );
            }
        }
    }
    if !remaining.is_empty() {
        text.push_str("\nThe following raised exceptions did not find a match");
    }
    for &j in remaining {
        let _ = write!(text, "\n  {}:", actual[j].repr()?.to_str()?);
        for (i, item) in exp.iter().enumerate() {
            if failed.contains(&i)
                && let PairResult::Failed(reason) = &table[i][j]
            {
                if !reason.starts_with('\n') {
                    text.push('\n');
                }
                text.push_str(&indent(reason, "    "));
            }
            if matches!(table[i][j], PairResult::Matched)
                && let Some(other) = paired[i]
            {
                let _ = write!(
                    text,
                    "\n    It matches `{}` which was paired with `{}`",
                    name(item)?,
                    actual[other].repr()?.to_str()?
                );
            }
        }
    }
    if exp.len() == actual.len() && possible(table, actual.len()) {
        text.push_str("\nThere exist a possible match when attempting an exhaustive check, but RaisesGroup uses a greedy algorithm. Please make your expected exceptions more stringent with `RaisesExc` etc so the greedy algorithm can function.");
    }
    Ok(text)
}

impl NativeRaisesGroupMatcher {
    fn options(&self, py: Python<'_>) -> PyResult<GroupOptions> {
        self.options
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .as_ref()
            .map(|o| o.clone_ref(py))
            .ok_or_else(|| PyRuntimeError::new_err("exception matcher has been cleared"))
    }
    fn failure(&self, reason: Option<String>) {
        *self
            .reason
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner) = reason;
    }
    fn match_unwrapped(
        &self,
        py: Python<'_>,
        opts: &GroupOptions,
        exception: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let expected = opts.expected.bind(py);
        let actual_name: String = exception.get_type().getattr("__name__")?.extract()?;
        let message = format!("`{actual_name}()` is not an exception group");
        if expected.len() != 1 {
            self.failure(Some(message));
            return Ok(false);
        }
        let result = compare(py, &expected.get_item(0)?, exception)?;
        if result.is_none() && opts.allow_unwrapped {
            return Ok(true);
        }
        self.failure(Some(if result.is_none() {
            format!("{message}, but would match with `allow_unwrapped=True`")
        } else if opts.allow_unwrapped {
            result.unwrap_or_default()
        } else {
            message
        }));
        Ok(false)
    }
    fn check_group(
        &self,
        py: Python<'_>,
        opts: &GroupOptions,
        exception: &Bound<'_, PyAny>,
        actual: &[Bound<'_, PyAny>],
    ) -> PyResult<Option<String>> {
        let expected = opts.expected.bind(py);
        if let Some(check) = &opts.common.check
            && !check.bind(py).call1((exception,))?.is_truthy()?
        {
            let representation = if self.nested.load(Ordering::Relaxed) {
                String::new()
            } else {
                format!(" {}", check.bind(py).repr()?.to_str()?)
            };
            let mut reason = format!(
                "check{representation} did not return True on the {}",
                exception
                    .get_type()
                    .getattr("__name__")?
                    .extract::<String>()?
            );
            if expected.len() == 1 && actual.len() == 1 {
                let item = expected.get_item(0)?;
                if item.is_instance_of::<PyType>()
                    && check.bind(py).call1((&actual[0],))?.is_truthy()?
                {
                    let name = name(&item)?;
                    let _ = write!(
                        reason,
                        ", but did return True for the expected {name}. You might want RaisesGroup(RaisesExc({name}, check=<...>))"
                    );
                }
            }
            return Ok(Some(reason));
        }
        Ok(None)
    }
}
#[pymethods]
impl NativeRaisesGroupMatcher {
    #[new]
    #[pyo3(signature = (expected, *, pattern=None, check=None, allow_unwrapped=false, flatten_subgroups=false))]
    fn new(
        py: Python<'_>,
        expected: &Bound<'_, PyTuple>,
        pattern: Option<&Bound<'_, PyAny>>,
        check: Option<&Bound<'_, PyAny>>,
        allow_unwrapped: bool,
        flatten_subgroups: bool,
    ) -> PyResult<Self> {
        let base_type = py.get_type::<PyBaseException>();
        let common = options::build(py, Some(base_type.as_any()), pattern, check)?;
        let raises = py.import("vfy.independent.raises")?;
        let group_type = raises.getattr("RaisesGroup")?;
        let leaf_type = raises.getattr("RaisesExc")?;
        if allow_unwrapped && expected.len() > 1 {
            return Err(PyValueError::new_err(
                "You cannot specify multiple exceptions with `allow_unwrapped=True.` If you want to match one of multiple possible exceptions you should use a `RaisesExc`. E.g. `RaisesExc(check=lambda e: isinstance(e, (...)))`",
            ));
        }
        if allow_unwrapped && expected.get_item(0)?.is_instance(&group_type)? {
            return Err(PyValueError::new_err(
                "`allow_unwrapped=True` has no effect when expecting a `RaisesGroup`. You might want it in the expected `RaisesGroup`, or `flatten_subgroups=True` if you don't care about the structure.",
            ));
        }
        if allow_unwrapped && (pattern.is_some() || check.is_some()) {
            return Err(PyValueError::new_err(
                "`allow_unwrapped=True` bypasses the `match` and `check` parameters if the exception is unwrapped. If you intended to match/check the exception you should use a `RaisesExc` object. If you want to match/check the exceptiongroup when the exception *is* wrapped you need to do e.g. `if isinstance(exc.value, ExceptionGroup): assert RaisesGroup(...).matches(exc.value)` afterwards.",
            ));
        }
        let mut normalized = Vec::new();
        let mut base = false;
        for item in expected.iter() {
            if item.is_instance(&group_type)? || item.is_instance(&leaf_type)? {
                if flatten_subgroups && item.is_instance(&group_type)? {
                    return Err(PyValueError::new_err(
                        "You cannot specify a nested structure inside a RaisesGroup with `flatten_subgroups=True`. The parameter will flatten subgroups in the raised exceptiongroup before matching, which would never match a nested structure.",
                    ));
                }
                base |= item.getattr("is_baseexception")?.is_truthy()?;
                item.getattr("_matcher")?.call_method0("set_nested")?;
                normalized.push(item.unbind());
            } else if item.is_instance_of::<PyTuple>() {
                return Err(PyTypeError::new_err(
                    "Expected a BaseException type, RaisesExc, or RaisesGroup, but got 'tuple'.\nRaisesGroup does not support tuples of exception types when expecting one of several possible exception types like RaisesExc.\nIf you meant to expect a group with multiple exceptions, list them as separate arguments.",
                ));
            } else {
                let parsed = options::build(py, Some(&item), None, None).map_err(|error| {
                    let text = error
                        .value(py)
                        .str()
                        .ok()
                        .and_then(|s| s.to_str().ok().map(str::to_owned))
                        .unwrap_or_default();
                    let text = text.replacen(
                        "Expected a BaseException type,",
                        "Expected a BaseException type, RaisesExc, or RaisesGroup,",
                        1,
                    );
                    if error.is_instance_of::<PyTypeError>(py) {
                        PyTypeError::new_err(text)
                    } else {
                        PyValueError::new_err(text)
                    }
                })?;
                base |= parsed.is_baseexception;
                normalized.push(parsed.expected.bind(py).get_item(0)?.unbind());
            }
        }
        Ok(Self {
            options: Mutex::new(Some(GroupOptions {
                common,
                expected: PyTuple::new(py, normalized)?.unbind(),
                allow_unwrapped,
                flatten: flatten_subgroups,
                base,
            })),
            reason: Mutex::new(None),
            nested: AtomicBool::default(),
        })
    }
    fn matches(&self, py: Python<'_>, exception: Option<&Bound<'_, PyAny>>) -> PyResult<bool> {
        self.failure(None);
        let opts = self.options(py)?;
        let expected = opts.expected.bind(py);
        let Some(exception) = exception else {
            self.failure(Some("exception is None".to_owned()));
            return Ok(false);
        };
        if !is_group(py, exception)? {
            return self.match_unwrapped(py, &opts, exception);
        }
        let exceptions = exception.getattr("exceptions")?;
        let actual = group_children(py, &exceptions, opts.flatten)?;
        if let Some(pattern) = &opts.common.pattern
            && let Some(mut reason) = format::regex_failure(
                py,
                exception,
                pattern.bind(py),
                format::Diagnostic::Matcher(opts.common.raw_pattern.as_deref()),
            )?
        {
            if expected.len() == 1 && actual.len() == 1 {
                let item = expected.get_item(0)?;
                if item.is_instance_of::<PyType>()
                    && actual[0].is_instance(&item)?
                    && format::regex_failure(
                        py,
                        &actual[0],
                        pattern.bind(py),
                        format::Diagnostic::Matcher(opts.common.raw_pattern.as_deref()),
                    )?
                    .is_none()
                {
                    let _ = write!(
                        reason,
                        "\n but matched the expected `{}`.\n You might want `RaisesGroup(RaisesExc({}, match={}))`",
                        name(&item)?,
                        name(&item)?,
                        format::display_pattern(py, pattern.bind(py))?
                            .repr()?
                            .to_str()?
                    );
                }
            }
            self.failure(Some(reason));
            return Ok(false);
        }
        if let Some(mut reason) = pair(py, expected, &actual)? {
            let group_type = py
                .import("vfy.independent.raises")?
                .getattr("RaisesGroup")?;
            let has_nested_expected = expected.iter().try_fold(false, |found, e| {
                Ok::<_, PyErr>(found || e.is_instance(&group_type)?)
            })?;
            let has_nested_actual = actual
                .iter()
                .try_fold(false, |found, e| Ok::<_, PyErr>(found || is_group(py, e)?))?;
            if !opts.flatten && !has_nested_expected && has_nested_actual {
                let mut flat = Vec::new();
                flatten(py, &exceptions, &mut flat)?;
                if pair(py, expected, &flat)?.is_none() {
                    let indent = if reason.contains('\n') { "" } else { "  " };
                    let _ = write!(
                        reason,
                        "\n{indent}Did you mean to use `flatten_subgroups=True`?"
                    );
                }
            }
            self.failure(Some(reason));
            return Ok(false);
        }
        if let Some(reason) = self.check_group(py, &opts, exception, &actual)? {
            self.failure(Some(reason));
            return Ok(false);
        }
        Ok(true)
    }
    fn set_nested(&self) {
        self.nested.store(true, Ordering::Relaxed);
    }
    #[getter]
    fn fail_reason(&self) -> Option<String> {
        self.reason
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .clone()
    }
    #[getter]
    fn expected_exceptions(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        Ok(self.options(py)?.expected)
    }
    #[getter]
    fn is_baseexception(&self, py: Python<'_>) -> PyResult<bool> {
        Ok(self.options(py)?.base)
    }
    #[getter]
    fn allow_unwrapped(&self, py: Python<'_>) -> PyResult<bool> {
        Ok(self.options(py)?.allow_unwrapped)
    }
    #[getter]
    fn flatten_subgroups(&self, py: Python<'_>) -> PyResult<bool> {
        Ok(self.options(py)?.flatten)
    }
    #[getter(pattern)]
    fn pattern_value(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        Ok(self.options(py)?.common.pattern)
    }
    #[getter(check)]
    fn check_value(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        Ok(self.options(py)?.common.check)
    }
    fn description(&self, py: Python<'_>) -> PyResult<String> {
        let opts = self.options(py)?;
        let mut fields = opts
            .expected
            .bind(py)
            .iter()
            .map(|e| name(&e))
            .collect::<PyResult<Vec<_>>>()?;
        if opts.allow_unwrapped {
            fields.push("allow_unwrapped=True".into());
        }
        if opts.flatten {
            fields.push("flatten_subgroups=True".into());
        }
        if let Some(pattern) = opts.common.pattern {
            fields.push(format!(
                "match={}",
                format::display_pattern(py, pattern.bind(py))?
                    .repr()?
                    .to_str()?
            ));
        }
        if let Some(check) = opts.common.check {
            fields.push(format!("check={}", check.bind(py).repr()?.to_str()?));
        }
        Ok(format!("RaisesGroup({})", fields.join(", ")))
    }
    fn expected_type(&self, py: Python<'_>) -> PyResult<String> {
        let opts = self.options(py)?;
        let group_type = py
            .import("vfy.independent.raises")?
            .getattr("RaisesGroup")?;
        let names = opts
            .expected
            .bind(py)
            .iter()
            .map(|e| {
                if e.is_instance(&group_type)? {
                    e.call_method0("expected_type")?.extract()
                } else {
                    name(&e)
                }
            })
            .collect::<PyResult<Vec<String>>>()?;
        Ok(format!(
            "{}ExceptionGroup({})",
            if opts.base { "Base" } else { "" },
            names.join(", ")
        ))
    }
    #[expect(
        clippy::needless_pass_by_value,
        reason = "PyO3 passes GC visitors by value"
    )]
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        let guard = self
            .options
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if let Some(opts) = guard.as_ref() {
            visit.call(&opts.expected)?;
            visit.call(&opts.common.expected)?;
            visit.call(&opts.common.pattern)?;
            visit.call(&opts.common.check)?;
        }
        Ok(())
    }
    fn __clear__(&self) {
        let removed = self
            .options
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .take();
        drop(removed);
    }
}
