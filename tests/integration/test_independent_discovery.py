"""Configured independent discovery preserves pytest's selected execution order."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.support import VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_CASE_SOURCE = """from pathlib import Path

def test_first(request):
    with Path('events').open('a') as output:
        output.write(request.node.nodeid + '\\n')

def test_second(request):
    with Path('events').open('a') as output:
        output.write(request.node.nodeid + '\\n')
"""

_MISSING_TESTPATHS_MESSAGE = (
    "No files were found in testpaths; consider removing or adjusting your testpaths "
    "configuration. Searching recursively from the current directory instead."
)
_WHEEL_WARNING_FILTERS = "filterwarnings =\n    error\n    ignore::Warning:_pytest.*\n"
_CONFIG_WARNING_PLUGIN = """import json
from pathlib import Path

import pytest

def record(event, **details):
    with Path('events.jsonl').open('a', encoding='utf-8') as output:
        output.write(json.dumps(dict(event=event, **details)) + '\\n')

@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    record('command')

def pytest_configure(config):
    record('configure')

def pytest_sessionstart(session):
    record('sessionstart')

def pytest_warning_recorded(warning_message, when, nodeid, location):
    record(
        'warning',
        message=str(warning_message.message),
        category=warning_message.category is pytest.PytestConfigWarning,
        when=when,
        nodeid=nodeid,
        filename=warning_message.filename,
        lineno=warning_message.lineno,
        location=location,
    )
"""


@pytest.mark.parametrize(
    ("testpaths", "filters", "options", "status", "visible"),
    [
        pytest.param("missing", "", (), 0, True, id="visible"),
        pytest.param("missing", _WHEEL_WARNING_FILTERS, (), 0, False, id="wheel-filters"),
        pytest.param("missing", "filterwarnings = error\n", (), 1, False, id="error"),
        pytest.param(
            "missing",
            _WHEEL_WARNING_FILTERS,
            ("-W", "error:No files were found in testpaths"),
            1,
            False,
            id="cli-precedence",
        ),
        pytest.param(
            "missing", "filterwarnings = error\n", ("-p", "no:warnings"), 0, False, id="blocked"
        ),
        pytest.param(
            "missing", "filterwarnings = error\n", ("tests",), 0, False, id="explicit-target"
        ),
        pytest.param(
            "missing",
            "filterwarnings = error\n",
            ("missing_explicit.py",),
            4,
            False,
            id="missing-explicit-target",
        ),
        pytest.param("tests", "filterwarnings = error\n", (), 0, False, id="matched-testpaths"),
    ],
)
def test_testpaths_fallback_warns_before_session_with_pytest_filters(
    tmp_path: Path,
    testpaths: str,
    filters: str,
    options: tuple[str, ...],
    status: int,
    visible: bool,
) -> None:
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", f"[pytest]\ntestpaths = {testpaths}\n{filters}")
        project.write("warning_observer.py", _CONFIG_WARNING_PLUGIN)
        project.write("tests/test_smoke.py", "def test_literal(): pass\n")
        result = project.run_engine(
            engine,
            "-p",
            "warning_observer",
            "--strict-config",
            "--collect-only",
            "-q",
            *options,
            env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        )
        result.expect(status)
        transcript = result.stdout + result.stderr
        events_path = project.root / "events.jsonl"
        events = (
            [json.loads(line) for line in events_path.read_text().splitlines()]
            if events_path.exists()
            else []
        )
        assert "INTERNALERROR" not in transcript
        assert (_MISSING_TESTPATHS_MESSAGE in transcript) == (visible or status == 1)
        assert ("tests/test_smoke.py::test_literal" in result.stdout.splitlines()) == (status == 0)
        assert [event["event"] for event in events] == (
            [] if status == 1 else ["warning"] * visible + ["command", "configure", "sessionstart"]
        )
        if status == 4:
            assert "missing_explicit.py" in transcript
        if visible:
            warning = events[0]
            assert warning["message"] == _MISSING_TESTPATHS_MESSAGE
            assert warning["category"]
            assert (warning["when"], warning["nodeid"]) == ("config", "")
            filename, lineno, function = warning["location"]
            assert (filename, lineno) == (warning["filename"], warning["lineno"])
            assert lineno > 0
            origin = (
                ("_pytest/config/__init__.py", "parse")
                if engine == "stock"
                else ("independent/configuration.rs", "missing_testpaths")
            )
            assert Path(filename).as_posix().endswith(origin[0])
            assert function == origin[1]


def test_config_module_warning_filter_preserves_user_warning_attribution(tmp_path: Path) -> None:
    for engine in ("stock", "native"):
        project = VfyProject(tmp_path / engine)
        project.write("pytest.ini", f"[pytest]\ntestpaths = missing\n{_WHEEL_WARNING_FILTERS}")
        project.write(
            "tests/test_user_warning.py",
            f"""import warnings
import pytest

def test_user_warning():
    warnings.warn({_MISSING_TESTPATHS_MESSAGE!r}, pytest.PytestConfigWarning)
""",
        )
        result = project.run_engine(engine, "-q", env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
        result.expect(1)
        assert "1 failed" in result.stdout
        assert "tests/test_user_warning.py" in result.stdout
        assert _MISSING_TESTPATHS_MESSAGE in result.stdout


def test_parallel_testpaths_fallback_reports_one_config_warning(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", "[pytest]\ntestpaths = missing\n")
    project.write("tests/test_a.py", "def test_a(): pass\n")
    project.write("tests/test_b.py", "def test_b(): pass\n")
    result = project.run_engine(
        "native",
        "-q",
        "-j",
        "2",
        "--native-scheduling=file",
        "--native-result-json=result.json",
        env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "VFY_WORKER_START": "exec"},
    )
    result.expect(0)
    record = json.loads((tmp_path / "result.json").read_text())
    assert record["execution_topology"]["active_workers"] == 2
    assert record["counts"]["passed"] == 2
    assert [warning["nodeid"] for warning in record["warnings"]] == [""]
    assert result.stdout.count(_MISSING_TESTPATHS_MESSAGE) == 1


def _assert_execution_matches_pytest(
    project: VfyProject,
    arguments: list[str],
    expected: list[str],
    *,
    deselected: list[str] | None = None,
) -> None:
    oracle = project.run_pytest("-q", *arguments, load_xdist=False)
    oracle.expect(0)
    events = project.root / "events"
    assert events.read_text().splitlines() == expected
    events.unlink()

    independent = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--native-result-json=results.json",
        *arguments,
    )
    independent.expect(0)
    assert events.read_text().splitlines() == expected
    record = json.loads((project.root / "results.json").read_text())
    assert [case["nodeid"] for case in record["cases"]] == expected
    if deselected is not None:
        assert record["deselected_nodeids"] == deselected


@pytest.mark.parametrize(
    ("filename", "configuration"),
    [
        (
            "pytest.ini",
            "[pytest]\ntestpaths = suite/unit*\npython_files = check_*.py\n"
            "python_functions = check\npython_classes = Spec*\nnorecursedirs = excluded\n",
        ),
        (
            "pytest.toml",
            "[pytest]\ntestpaths = ['suite/unit*']\npython_files = ['check_*.py']\n"
            "python_functions = ['check']\npython_classes = ['Spec*']\n"
            "norecursedirs = ['excluded']\n",
        ),
    ],
)
def test_configured_names_testpaths_and_recursion_match_pytest(
    tmp_path: Path, filename: str, configuration: str
) -> None:
    project = VfyProject(tmp_path)
    project.write(filename, configuration)
    source = _CASE_SOURCE.replace("test_first", "check_first").replace(
        "test_second", "check_second"
    )
    source += """
class Special:
    def check_class(self, request):
        with Path('events').open('a') as output:
            output.write(request.node.nodeid + '\\n')
"""
    for name in (
        "suite/unit_a/check_a.py",
        "suite/unit_a/.hidden/check_hidden.py",
        "suite/unit_a/excluded/check_excluded.py",
        "suite/unit_b/check_b.py",
        "check_outside.py",
    ):
        project.write(name, source)
    project.write(
        "suite/unit_a/test_unselected.py", "raise AssertionError('wrong naming pattern')\n"
    )

    _assert_execution_matches_pytest(
        project,
        [],
        [
            f"{path}::{name}"
            for path in (
                "suite/unit_a/.hidden/check_hidden.py",
                "suite/unit_a/check_a.py",
                "suite/unit_b/check_b.py",
            )
            for name in ("check_first", "check_second", "Special::check_class")
        ],
    )


@pytest.mark.parametrize(
    ("testpaths", "expected_files"),
    [
        ("suite/**", ["suite/nested/test_nested.py", "suite/test_top.py"]),
        (
            "suite/*",
            ["suite/helper.py", "suite/nested/test_nested.py", "suite/test_top.py"],
        ),
    ],
)
def test_testpaths_globs_preserve_directory_precedence_over_explicit_files(
    tmp_path: Path, testpaths: str, expected_files: list[str]
) -> None:
    project = VfyProject(tmp_path)
    project.write("pytest.ini", f"[pytest]\ntestpaths = {testpaths}\n")
    for name in (
        "suite/helper.py",
        "suite/test_top.py",
        "suite/nested/extra.py",
        "suite/nested/test_nested.py",
    ):
        project.write(name, _CASE_SOURCE)

    _assert_execution_matches_pytest(
        project,
        [],
        [f"{path}::{name}" for path in expected_files for name in ("test_first", "test_second")],
    )


def test_explicit_targets_keep_order_and_bypass_file_name_and_ignore_filters(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_z.py", _CASE_SOURCE)
    project.write("helper.py", _CASE_SOURCE)

    _assert_execution_matches_pytest(
        project,
        [
            "test_z.py",
            "helper.py::test_second",
            "helper.py::test_first",
            "--ignore=helper.py",
        ],
        [
            "test_z.py::test_first",
            "test_z.py::test_second",
            "helper.py::test_second",
            "helper.py::test_first",
        ],
    )


@pytest.mark.parametrize(
    ("last_target", "expected"),
    [
        (
            "test_a.py::test_first",
            [
                "test_a.py::test_second",
                "test_b.py::test_first",
                "test_b.py::test_second",
                "test_a.py::test_first",
            ],
        ),
        (
            "test_a.py",
            [
                "test_b.py::test_first",
                "test_b.py::test_second",
                "test_a.py::test_first",
                "test_a.py::test_second",
            ],
        ),
    ],
)
def test_interleaved_selectors_and_later_bare_file_precedence_match_pytest(
    tmp_path: Path, last_target: str, expected: list[str]
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_a.py", _CASE_SOURCE)
    project.write("test_b.py", _CASE_SOURCE)

    _assert_execution_matches_pytest(
        project, ["test_a.py::test_second", "test_b.py", last_target], expected
    )


def test_missing_explicit_selector_reports_usage_error_without_running_tests(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_cases.py", _CASE_SOURCE)
    selector = "test_cases.py::test_missing"

    oracle = project.run_pytest("-q", selector, load_xdist=False)
    oracle.expect(4)
    assert "not found" in oracle.stderr
    assert not (tmp_path / "events").exists()

    independent = project.run_vfy("test", "--engine=native", "--no-cov", selector)
    independent.expect(4)
    assert "not found" in independent.stderr
    assert not (tmp_path / "events").exists()


def test_ignored_paths_globs_and_deselection_match_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_keep.py", _CASE_SOURCE)
    project.write(
        "ignored/test_unselected.py", "raise AssertionError('ignored directory imported')\n"
    )
    project.write("nested/test_drop.py", "raise AssertionError('ignored file imported')\n")

    _assert_execution_matches_pytest(
        project,
        [
            "--ignore=ignored",
            "--ignore-glob=*/test_drop.py",
            "--deselect=test_keep.py::test_first",
        ],
        ["test_keep.py::test_second"],
        deselected=["test_keep.py::test_first"],
    )


def test_invocation_subdirectory_uses_local_suite_and_root_relative_nodeids(tmp_path: Path) -> None:
    root_project = VfyProject(tmp_path)
    root_project.write("pytest.ini", "[pytest]\ntestpaths = unit\n")
    root_project.write(
        "unit/test_outside.py", "raise AssertionError('testpaths used below root')\n"
    )
    root_project.write("other/test_local.py", _CASE_SOURCE)
    project = VfyProject(tmp_path / "other")

    _assert_execution_matches_pytest(
        project,
        [],
        ["other/test_local.py::test_first", "other/test_local.py::test_second"],
    )


def test_symlink_directory_spelling_and_default_directory_filters_match_pytest(
    tmp_path: Path,
) -> None:
    project = VfyProject(tmp_path)
    project.write("real/test_cases.py", _CASE_SOURCE)
    project.write("target/test_target.py", _CASE_SOURCE)
    project.write(".hidden/test_hidden.py", "raise AssertionError('hidden directory imported')\n")
    try:
        (tmp_path / "alias").symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlinks are unavailable: {error}")

    _assert_execution_matches_pytest(
        project,
        [],
        [
            f"{path}::{name}"
            for path in ("alias/test_cases.py", "real/test_cases.py", "target/test_target.py")
            for name in ("test_first", "test_second")
        ],
    )


def test_explicit_hidden_directory_bypasses_default_and_ignore_filters(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write(".hidden/test_cases.py", _CASE_SOURCE)

    _assert_execution_matches_pytest(
        project,
        [".hidden", "--ignore=.hidden"],
        [".hidden/test_cases.py::test_first", ".hidden/test_cases.py::test_second"],
    )
