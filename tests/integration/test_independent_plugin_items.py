"""Plug-in collectors and items match pytest through the public protocol."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support import ENGINE_NAMES, CommandResult, VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest


def _run(project: VfyProject, engine: str, *arguments: str) -> CommandResult:
    return project.run_engine(engine, "-q", *arguments, stock=("-p", "no:cacheprovider"))


def _output(result: CommandResult) -> list[str]:
    return [re.sub(r" in [0-9.]+s$", "", line) for line in result.stdout.splitlines()]


def _differential(project: VfyProject, *arguments: str) -> CommandResult:
    stock, independent = (_run(project, engine, *arguments) for engine in ENGINE_NAMES)
    assert independent.returncode == stock.returncode, independent.stdout + independent.stderr
    assert _output(independent) == _output(stock)
    return independent


def test_collect_file_items_run_and_report_like_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        """import pytest


class UsecaseError(Exception):
    pass


def pytest_collect_file(parent, file_path):
    if file_path.suffix == ".case" and file_path.name.startswith("test"):
        return CaseFile.from_parent(parent, path=file_path)


class CaseFile(pytest.File):
    def collect(self):
        for line in self.path.read_text().splitlines():
            name, _, expected = line.partition("=")
            yield CaseItem.from_parent(self, name=name, expected=expected)


class CaseItem(pytest.Item):
    def __init__(self, *, expected, **kwargs):
        super().__init__(**kwargs)
        self.expected = expected

    def runtest(self):
        if self.expected != "ok":
            raise UsecaseError(self, self.expected)

    def repr_failure(self, excinfo):
        if isinstance(excinfo.value, UsecaseError):
            return f"usecase execution failed: {excinfo.value.args[1]}"
        return super().repr_failure(excinfo)

    def reportinfo(self):
        return self.path, 0, f"usecase: {self.name}"
""",
    )
    project.write("test_cases.case", "first=ok\nsecond=broken\nthird=ok\n")
    project.write("test_plain.py", "def test_plain():\n    pass\n")

    result = _differential(project)

    assert result.returncode == 1
    assert "_ usecase: second _" in result.stdout


def test_item_repr_failure_filters_its_traceback_like_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        """import pytest

hide_arguments = []


def hide_when_called(excinfo):
    hide_arguments.append(type(excinfo).__name__)
    return True


def hidden():
    __tracebackhide__ = True
    conditional()


def conditional():
    __tracebackhide__ = hide_when_called
    visible()


def visible():
    raise ValueError("boom")


def pytest_collect_file(parent, file_path):
    if file_path.suffix == ".case":
        return CaseFile.from_parent(parent, path=file_path)


class CaseFile(pytest.File):
    def collect(self):
        yield CaseItem.from_parent(self, name="case")


class CaseItem(pytest.Item):
    def runtest(self):
        hidden()

    def repr_failure(self, excinfo):
        def names(traceback):
            return [entry.name for entry in traceback if entry.path.name == "conftest.py"]

        lines = [
            f"all: {names(excinfo.traceback)}",
            f"excinfo: {names(excinfo.traceback.filter(excinfo))}",
            f"hide_arguments: {hide_arguments}",
            f"callable: {names(excinfo.traceback.filter(lambda entry: entry.name != 'visible'))}",
        ]
        try:
            excinfo.traceback.filter()
        except TypeError:
            lines.append("no filter: TypeError")
        return "\\n".join(lines)

    def reportinfo(self):
        return self.path, 0, f"case: {self.name}"
""",
    )
    project.write("test_items.case", "")

    result = _differential(project)

    assert result.returncode == 1
    assert "excinfo: ['runtest', 'visible']" in result.stdout
    assert "hide_arguments: ['ExceptionInfo']" in result.stdout


def test_doctest_modules_failure_matches_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pkg/mod.py",
        '''def add(a, b):
    """
    >>> add(1, 2)
    3
    >>> add(2, 2)
    5
    """
    return a + b


def sub(a, b):
    """
    >>> sub(3, 1)
    2
    """
    return a - b
''',
    )
    project.write("pkg/__init__.py", "")

    result = _differential(project, "--doctest-modules", "pkg")

    assert result.returncode == 1
    assert "[doctest] pkg.mod.add" in result.stdout


@pytest.mark.parametrize("hook_result", ["None", "[]"])
def test_pycollect_makeitem_marks_reach_native_items(tmp_path: Path, hook_result: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        f"""import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makeitem(collector, name, obj):
    if collector.istestfunction(obj, name) and name.endswith("_slow"):
        pytest.mark.skip(reason="slow")(obj)
    return {hook_result} if name == "helper_value" else None
""",
    )
    project.write(
        "test_marks.py",
        "helper_value = 1\n\n\ndef test_fast():\n    pass\n\n\ndef test_case_slow():\n    pass\n",
    )

    result = _differential(project, "-rs")

    assert result.returncode == 0


def test_pycollect_makeitem_wraps_and_replaces_the_live_default(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        r"""from pathlib import Path
import pytest


class Replacement(pytest.Collector):
    def collect(self):
        return [Probe.from_parent(self, name="replacement")]


class Probe(pytest.Item):
    def runtest(self):
        assert self.name in {"replacement", "plugin_override"}


@pytest.hookimpl(specname="pytest_pycollect_makeitem")
def pytest_override_candidate(collector, name, obj):
    if name == "test_plugin_first":
        return Probe.from_parent(collector, name="plugin_override")


@pytest.hookimpl(trylast=True, specname="pytest_pycollect_makeitem")
def pytest_last_candidate(collector, name, obj):
    if name == "test_kept":
        raise AssertionError("the earlier default should handle this function")


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_pycollect_makeitem(collector, name, obj):
    outcome = yield
    result = outcome.get_result()
    if name in {"test_original", "test_ignored"}:
        assert isinstance(result[0], pytest.Function)
        if name == "test_ignored":
            outcome.force_result(None)
        else:
            outcome.force_result(Replacement.from_parent(collector, name=name))


def pytest_configure(config):
    def before(hook, implementations, kwargs):
        if hook == "pytest_pycollect_makeitem" and kwargs["name"] == "test_kept":
            priorities = [impl.trylast for impl in implementations if impl.plugin_name == "python"]
            assert priorities == [True]

    config.add_cleanup(config.pluginmanager.add_hookcall_monitoring(before, lambda *args: None))


def pytest_collection_finish(session):
    Path("nodeids.txt").write_text("\n".join(item.nodeid for item in session.items))
""",
    )
    project.write(
        "test_items.py",
        """def test_original():
    raise AssertionError("replaced")


def test_ignored():
    raise AssertionError("ignored")


def test_kept():
    pass


def test_plugin_first():
    raise AssertionError("plugin override was bypassed")
""",
    )
    expected = [
        "test_items.py::test_original::replacement",
        "test_items.py::test_kept",
        "test_items.py::plugin_override",
    ]
    for engine in ENGINE_NAMES:
        result = _run(project, engine)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "3 passed" in result.stdout
        inventory = project.root / "nodeids.txt"
        assert inventory.read_text().splitlines() == expected
        inventory.unlink()


def test_conftest_import_error_is_reported_like_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("tests/conftest.py", "import helper_that_does_not_exist\n")
    project.write("tests/test_body.py", "def test_body():\n    pass\n")

    stock, independent = (_run(project, engine) for engine in ENGINE_NAMES)

    assert independent.returncode == stock.returncode == 4
    assert independent.stderr == stock.stderr


def test_package_initializer_imports_as_its_package(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "pkg/__init__.py",
        'def engine():\n    """\n    >>> engine()\n    1\n    """\n    return 1\n',
    )
    project.write(
        "tests/test_pkg.py", "import pkg\n\n\ndef test_engine():\n    assert pkg.engine() == 1\n"
    )

    result = _differential(project, "--doctest-modules", "--import-mode=importlib")

    assert result.returncode == 0


def test_module_plugin_declarations_provide_fixtures(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "declared_plugin.py",
        """import pytest

@pytest.fixture
def declared_fixture():
    return "from the declared plugin"
""",
    )
    project.write(
        "test_declaring.py",
        """pytest_plugins = ["declared_plugin"]

def test_uses_declared_plugin(declared_fixture):
    assert declared_fixture == "from the declared plugin"
""",
    )
    project.write(
        "test_later.py",
        """def test_uses_already_registered_plugin(declared_fixture):
    assert declared_fixture == "from the declared plugin"
""",
    )
    assert _differential(project).returncode == 0


def test_nested_classes_collect_with_parent_fixtures_and_marks(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_nested.py",
        """import pytest

@pytest.mark.usefixtures("outer")
class TestOuter:
    @pytest.fixture
    def outer(self, request):
        assert isinstance(self, TestOuter)
        assert request.cls is not None
        return "outer fixture"

    def test_outer(self, outer):
        assert outer == "outer fixture"

    class TestInner:
        def test_inner(self, request):
            assert request.cls is TestOuter.TestInner
            assert request.node.nodeid == "test_nested.py::TestOuter::TestInner::test_inner"
            assert "outer" in request.fixturenames
            assert request.getfixturevalue("outer") == "outer fixture"

    class TestHidden:
        __test__ = False

        def test_hidden(self):
            pytest.fail("hidden test class")
""",
    )
    nested = "test_nested.py::TestOuter::TestInner::test_inner"
    for engine in ENGINE_NAMES:
        collected = _run(project, engine, "--collect-only")
        collected.expect(0)
        assert nested in collected.stdout
    assert _differential(project).returncode == 0
    assert _differential(project, nested).returncode == 0


def test_nested_classes_share_the_outer_class_scope(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_scope.py",
        """from pathlib import Path

import pytest

@pytest.fixture(scope="class")
def shared():
    with Path("events.txt").open("a") as events:
        events.write("setup\\n")
    yield
    with Path("events.txt").open("a") as events:
        events.write("teardown\\n")

class TestOuter:
    def test_a(self, shared):
        pass

    class TestInner:
        def test_b(self, shared):
            pass

    def test_d(self, shared):
        pass
""",
    )
    events = tmp_path / "events.txt"
    observed = []
    for run in (lambda: project.run_pytest("-q"), lambda: project.run_engine("native", "-q")):
        events.unlink(missing_ok=True)
        run().expect(0)
        observed.append(events.read_text())
    assert observed[0] == observed[1]
