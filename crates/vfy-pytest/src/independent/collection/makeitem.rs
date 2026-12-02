//! Dispatch function collection through the live pytest hook and its native default.

use super::arena::{self, CollectionNodeId, CollectionNodeKind};
use crate::hooks::NativeHookRegistry;
use crate::independent::{Collector, collection_state::OwnedCollector};
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::cell::RefCell;
use std::sync::Arc;
use vfy_core::independent_collection::CollectionFile;
use vfy_core::test_plan::FixtureChains;

#[derive(Clone, Copy)]
pub(super) struct FunctionCandidate<'a, 'py> {
    pub(super) file: &'a CollectionFile,
    pub(super) collector: &'a Bound<'py, PyAny>,
    pub(super) name: &'a str,
    pub(super) qualified_name: &'a str,
    pub(super) callable: &'a Bound<'py, PyAny>,
    pub(super) class_method: bool,
    pub(super) chains: &'a Arc<FixtureChains>,
}

impl<'py> FunctionCandidate<'_, 'py> {
    fn add(&self, collector: &mut Collector<'py>) -> PyResult<Vec<CollectionNodeId>> {
        let class = self
            .class_method
            .then(|| self.collector.getattr("obj"))
            .transpose()?;
        collector.add_test(
            self.file,
            self.qualified_name,
            self.callable,
            class.as_ref(),
            self.chains,
        )
    }
}

#[pyclass(frozen, unsendable)]
struct MakeItemDefault {
    state: RefCell<Option<OwnedCollector>>,
    file: CollectionFile,
    collector: Py<PyAny>,
    qualified_name: String,
    callable: Py<PyAny>,
    class_method: bool,
    chains: Arc<FixtureChains>,
}

#[pymethods]
impl MakeItemDefault {
    fn __call__(&self, py: Python<'_>) -> PyResult<Py<PyList>> {
        let state = self
            .state
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("collection hook default is unavailable"))?;
        let mut collector = state.bind(py);
        let result = (|| {
            let candidate = FunctionCandidate {
                file: &self.file,
                collector: self.collector.bind(py),
                name: "",
                qualified_name: &self.qualified_name,
                callable: self.callable.bind(py),
                class_method: self.class_method,
                chains: &self.chains,
            };
            let children = candidate.add(&mut collector)?;
            let context = collector
                .context
                .as_ref()
                .expect("configured collection session");
            let arena = arena::for_context(py, context)?;
            let result = PyList::empty(py);
            for id in children {
                result.append(arena.borrow().object(py, id)?)?;
            }
            Ok(result.unbind())
        })();
        self.state.replace(Some(OwnedCollector::new(collector)));
        result
    }
}

impl<'py> Collector<'py> {
    pub(super) fn collect_function(
        &mut self,
        candidate: FunctionCandidate<'_, 'py>,
    ) -> PyResult<Vec<CollectionNodeId>> {
        const HOOK: &str = "pytest_pycollect_makeitem";
        let py = self.py;
        let context = self
            .context
            .as_ref()
            .expect("configured collection session");
        let registry = context.registry.clone_ref(py);
        let registry = registry.bind(py);
        if registry
            .call_method1("get_hookimpls", (HOOK,))?
            .is_empty()?
        {
            return candidate.add(self);
        }
        let parent = candidate.collector;
        let kwargs = PyDict::new(py);
        kwargs.set_item("collector", parent)?;
        kwargs.set_item("name", candidate.name)?;
        kwargs.set_item("obj", candidate.callable)?;
        let path = &candidate.file.path;
        let removed = context.removed_plugins(py, path.parent().unwrap_or(path))?;
        let callback = Py::new(
            py,
            MakeItemDefault {
                state: RefCell::new(None),
                file: candidate.file.clone(),
                collector: parent.clone().unbind(),
                qualified_name: candidate.qualified_name.to_owned(),
                callable: candidate.callable.clone().unbind(),
                class_method: candidate.class_method,
                chains: Arc::clone(candidate.chains),
            },
        )?;
        let empty = Collector::new(py)?;
        let state = OwnedCollector::new(std::mem::replace(self, empty));
        callback.borrow(py).state.replace(Some(state));
        let result = NativeHookRegistry::call_first_result_with_trylast_default(
            registry,
            HOOK,
            &kwargs,
            removed.bind(py),
            callback.clone_ref(py).into_any(),
            "python",
        );
        let state = callback
            .borrow(py)
            .state
            .take()
            .expect("returned collection hook state");
        *self = state.bind(py);
        let result = result?.into_bound(py);
        if result.is_none() {
            return Ok(Vec::new());
        }
        let context = self
            .context
            .as_ref()
            .expect("configured collection session");
        let arena = arena::for_context(py, context)?;
        let parent_id = arena.borrow().find_object(parent)?;
        let mut visit = |node: Bound<'py, PyAny>| {
            let existing = arena.borrow().find_object(&node);
            if let Ok(id) = existing {
                return Ok(id);
            }
            let context = self
                .context
                .as_ref()
                .expect("configured collection session");
            let id = arena::custom(py, context, parent_id, &node)?;
            let is_item = arena.borrow().kind(id)? == CollectionNodeKind::CustomItem;
            if is_item {
                self.add_custom_item(id, None)?;
            }
            Ok(id)
        };
        if let Ok(list) = result.cast::<PyList>() {
            list.iter().map(visit).collect()
        } else {
            Ok(vec![visit(result)?])
        }
    }
}
