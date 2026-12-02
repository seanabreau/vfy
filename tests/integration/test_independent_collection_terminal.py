"""Collection IDs are live terminal output; vfy retains its compact count format."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.support import CommandResult, VfyProject
from tests.support.platforms import requires_native_pytest

pytestmark = requires_native_pytest

_DURATION = re.compile(r" in \d+\.\d{2}s\b")


def _without_duration(text: str) -> str:
    """Replace the wall-clock session duration that stock pytest also prints."""

    return _DURATION.sub(" in <duration>", text)


def _collect(
    project: VfyProject, engine: str, *arguments: str, expected_status: int = 0
) -> CommandResult:
    module = "pytest" if engine == "stock" else "vfy.independent.entry"
    result = project.run_python(
        "-B",
        "-m",
        module,
        "-q",
        "--collect-only",
        *arguments,
        env={"PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == expected_status, (result.stdout, result.stderr)
    return result


@pytest.mark.parametrize("workers", [1, 2])
def test_collect_only_summary_uses_live_reporter_state(tmp_path: Path, workers: int) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_case.py",
        "def test_keep_one(): pass\ndef test_keep_two(): pass\ndef test_omit(): pass\n",
    )
    project.write(
        "conftest.py",
        """import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

def snapshot(reporter):
    build = getattr(reporter, '_build_collect_only_summary_stats_line', None)
    return None if build is None else build()

def pytest_sessionstart(session):
    global reporter
    reporter = session.config.pluginmanager.getplugin('terminalreporter')

@pytest.hookimpl(wrapper=True)
def pytest_collectreport(report):
    global early
    result = yield
    if report.nodeid == 'test_case.py':
        early = snapshot(reporter)
    return result

def pytest_collection_finish(session):
    initial = snapshot(reporter)
    Path(f'live-collection-{os.getpid()}.json').write_text(json.dumps([early, initial]))

def pytest_terminal_summary(terminalreporter):
    if 'VFY_NATIVE_PARALLEL_INDEX' in os.environ:
        return
    reporter = terminalreporter
    reporter._numcollected = 3
    calls = []
    display = reporter._get_reports_to_display
    old_deselected = reporter.stats.get('deselected')
    reporter.stats['deselected'] = [SimpleNamespace(count_towards_summary=True)]

    def get_reports(key):
        calls.append(key)
        if key == 'error':
            reporter._numcollected = 7
        return display(key)

    reporter.stats['error'] = [SimpleNamespace(count_towards_summary=False),
                               SimpleNamespace(count_towards_summary=True)]
    reporter._get_reports_to_display = get_reports
    try:
        first = snapshot(reporter)
        if first is not None:
            first[0][0][1].clear()
        second = snapshot(reporter)
    finally:
        del reporter.stats['error']
        del reporter._get_reports_to_display
    class Count(int):
        def __ne__(self, other):
            return True

    del reporter.stats['deselected']
    reporter._numcollected = Count(1)
    try:
        plural = snapshot(reporter)
    finally:
        if old_deselected is not None:
            reporter.stats['deselected'] = old_deselected
    reporter._numcollected = 3
    Path('live-summary.json').write_text(json.dumps([first, second, calls, plural]))
""",
    )
    arguments = ("--collect-only", "-q", "-rN", "-k", "keep")
    footer = "2/3 tests collected (1 deselected) in <duration>"
    stock = project.run_pytest(*arguments, load_xdist=False).expect(0)
    assert footer in _without_duration(stock.stdout)
    receipt = project.root / "live-summary.json"
    collection = [
        [[["3 tests collected", {"green": True}]], "green"],
        [[["2/3 tests collected (1 deselected)", {"green": True}]], "green"],
    ]
    expected = [
        [[["6/7 tests collected (1 deselected)", {}], ["1 error", {"red": True}]], "red"],
        [
            [["6/7 tests collected (1 deselected)", {"green": True}], ["1 error", {"red": True}]],
            "red",
        ],
        ["deselected", "error", "deselected", "error"],
        [[["1 tests collected", {"green": True}]], "green"],
    ]
    assert json.loads(receipt.read_text()) == expected
    stock_collections = list(project.root.glob("live-collection-*.json"))
    assert len(stock_collections) == 1
    assert json.loads(stock_collections[0].read_text()) == collection
    stock_collections[0].unlink()
    receipt.unlink()
    native = project.run_vfy(
        "test", "--engine=native", "--no-cov", f"--workers={workers}", *arguments
    ).expect(0)
    assert json.loads(receipt.read_text()) == expected
    native_collections = list(project.root.glob("live-collection-*.json"))
    assert native_collections
    assert all(json.loads(path.read_text()) == collection for path in native_collections)
    assert footer in _without_duration(native.stdout)


def test_serial_collect_only_footer_counts_reported_deselection(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_keep(): pass\ndef test_removed(): pass\n")
    project.write(
        "conftest.py",
        """def pytest_collection_modifyitems(items):
    items.pop()
""",
    )
    arguments = ("--collect-only", "-q")
    stock = project.run_pytest(*arguments, load_xdist=False).expect(0)
    native = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=1",
        "--native-result-json=result.json",
        *arguments,
    ).expect(0)

    footer = "2 tests collected in <duration>"
    assert _without_duration(stock.stdout).splitlines()[-1] == footer
    assert _without_duration(native.stdout).splitlines()[-1] == footer
    record = json.loads((project.root / "result.json").read_text())
    assert record["deselected_nodeids"] == ["test_case.py::test_removed"]


@pytest.mark.parametrize("verbosity", ["-q", "-qq"])
def test_serial_collect_only_footer_reads_summary_hook_changes(
    tmp_path: Path, verbosity: str
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_case.py", "def test_value(): pass\n")
    project.write(
        "conftest.py",
        """from pathlib import Path
from types import SimpleNamespace

def pytest_terminal_summary(terminalreporter):
    reporter = terminalreporter
    original = reporter._get_reports_to_display

    def display(category):
        if category == 'error':
            reporter._numcollected = 4
            Path('formatted').touch()
        return original(category)

    reporter.stats['deselected'] = [SimpleNamespace(count_towards_summary=True)]
    reporter._get_reports_to_display = display
""",
    )
    arguments = ("--collect-only", verbosity)
    receipt = project.root / "formatted"
    for engine in ("stock", "native"):
        if engine == "stock":
            outcome = project.run_pytest(*arguments, load_xdist=False)
        else:
            outcome = project.run_vfy(
                "test", "--engine=native", "--no-cov", "--workers=1", *arguments
            )
        outcome.expect(0)
        if verbosity == "-q":
            assert receipt.is_file()
            receipt.unlink()
            assert _without_duration(outcome.stdout).splitlines()[-1] == (
                "3/4 tests collected (1 deselected) in <duration>"
            )
        else:
            assert not receipt.exists()
            assert "tests collected" not in outcome.stdout


@pytest.mark.parametrize("reporter_kind", ["builtin", "replacement"])
@pytest.mark.parametrize(
    ("scenario", "arguments", "status", "footer"),
    [
        ("full", (), 0, "3 tests collected"),
        ("filter", ("-k", "keep"), 0, "2/3 tests collected (1 deselected)"),
        ("silent", (), 0, "3 tests collected"),
        ("repeated", (), 0, "-1/3 tests collected (4 deselected)"),
        ("replicas", (), 0, "3 tests collected"),
        ("finish-hook", (), 0, "4 tests collected"),
        ("outer-finish", (), 0, "3 tests collected"),
        ("all-deselected", ("-k", "missing"), 5, "no tests collected (3 deselected)"),
        ("empty", (), 5, "no tests collected"),
    ],
)
def test_worker_collect_only_footer_uses_reporter_counts(
    tmp_path: Path,
    scenario: str,
    arguments: tuple[str, ...],
    status: int,
    footer: str,
    reporter_kind: str,
) -> None:
    project = VfyProject(tmp_path)
    if scenario != "empty":
        project.write(
            "test_case.py",
            "def test_keep_one(): pass\ndef test_keep_two(): pass\ndef test_other(): pass\n",
        )
    project.write(
        "conftest.py",
        """import os

import pytest
from _pytest.terminal import TerminalReporter

class Replacement(TerminalReporter):
    def summary_stats(self):
        return super().summary_stats()

@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    if os.environ['REPORTER_KIND'] == 'replacement':
        manager = config.pluginmanager
        manager.unregister(manager.get_plugin('terminalreporter'))
        manager.register(Replacement(config), 'terminalreporter')

def pytest_collection_modifyitems(config, items):
    scenario = os.environ['COLLECTION_SCENARIO']
    if scenario not in ('silent', 'repeated', 'replicas'):
        return
    omitted = items.pop()
    if scenario == 'repeated':
        for _ in range(4):
            config.hook.pytest_deselected(items=[omitted])
    if scenario == 'replicas' and os.environ.get('PYTEST_XDIST_WORKER') == 'gw1':
        config.hook.pytest_deselected(items=[omitted])

@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session):
    reporter = session.config.pluginmanager.get_plugin('terminalreporter')
    if os.environ['COLLECTION_SCENARIO'] == 'finish-hook':
        reporter._numcollected += 1
    result = yield
    if os.environ['COLLECTION_SCENARIO'] == 'outer-finish':
        reporter._numcollected += 1
    return result
""",
    )
    args = ("--collect-only", "-q", *arguments)
    env = {"COLLECTION_SCENARIO": scenario, "REPORTER_KIND": reporter_kind}
    stock = project.run_pytest(*args, env=env, load_xdist=False).expect(status)
    native = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        "--workers=2",
        "--native-result-json=result.json",
        *args,
        env=env,
    ).expect(status)
    expected = f"{footer} in <duration>"
    assert _without_duration(stock.stdout).splitlines()[-1] == expected
    assert _without_duration(native.stdout).splitlines()[-1] == expected
    record = json.loads((project.root / "result.json").read_text())
    assert "collect_only_counts" not in record
    if scenario == "repeated":
        assert record["deselected_nodeids"] == ["test_case.py::test_other"]


@pytest.mark.parametrize("edit", ["none", "bucket", "mapping", "reentrant"])
def test_custom_worker_footer_uses_worker_counts_only_with_default_display(
    tmp_path: Path, edit: str
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_case.py", "def test_keep_a(): pass\ndef test_keep_b(): pass\ndef test_other(): pass\n"
    )
    project.write(
        "conftest.py",
        """import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from _pytest.terminal import TerminalReporter


class Replacement(TerminalReporter):
    def summary_stats(self):
        edit = os.environ['FOOTER_EDIT']
        calls = []
        if edit == 'bucket':
            self._numcollected = 0
            self.stats['deselected'] = []
        elif edit == 'mapping':
            self._numcollected = 0
            self.stats = {}
        elif edit == 'reentrant':
            def display(key):
                calls.append(key)
                if key == 'error':
                    self._numcollected = 7
                    return []
                return [SimpleNamespace(count_towards_summary=True)]
            self._get_reports_to_display = display
        parts, _ = self.build_summary_stats_line()
        Path('footer.json').write_text(json.dumps([[text for text, _ in parts], calls]))


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    manager = config.pluginmanager
    manager.unregister(manager.get_plugin('terminalreporter'))
    manager.register(Replacement(config), 'terminalreporter')


def pytest_terminal_summary(terminalreporter):
    if 'PYTEST_XDIST_WORKER' not in os.environ:
        parts, _ = terminalreporter.build_summary_stats_line()
        Path('before-footer.json').write_text(json.dumps([text for text, _ in parts]))
""",
    )
    arguments = ("--collect-only", "-q", "-k", "keep", "test_case.py")
    env = {"FOOTER_EDIT": edit}
    project.run_pytest(*arguments, env=env, load_xdist=False).expect(0)
    footer = project.root / "footer.json"
    before = project.root / "before-footer.json"
    stock = json.loads(footer.read_text())
    assert json.loads(before.read_text()) == ["2/3 tests collected (1 deselected)"]
    project.run_vfy(
        "test", "--engine=native", "--no-cov", "--workers=2", *arguments, env=env
    ).expect(0)
    assert json.loads(before.read_text()) == ["no tests collected"]
    assert json.loads(footer.read_text()) == stock
    assert (
        stock
        == {
            "none": [["2/3 tests collected (1 deselected)"], []],
            "bucket": [["no tests collected"], []],
            "mapping": [["no tests collected"], []],
            "reentrant": [["6/7 tests collected (1 deselected)"], ["deselected", "error"]],
        }[edit]
    )


@pytest.mark.parametrize("mode", ["class", "instance", "builtin", "delegating"])
def test_very_quiet_worker_collect_only_only_counts_safe_custom_footers(
    tmp_path: Path, mode: str
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_case.py", "def test_keep_a(): pass\ndef test_keep_b(): pass\ndef test_other(): pass\n"
    )
    project.write(
        "conftest.py",
        """import os
from types import MethodType

import pytest
from _pytest.terminal import TerminalReporter


def render(reporter):
    parts, _ = reporter.build_summary_stats_line()
    reporter.write_line(', '.join(text for text, _ in parts))


class Replacement(TerminalReporter):
    summary_stats = render


class Delegating(TerminalReporter):
    def summary_stats(self):
        return super().summary_stats()


class UnreadDeselection:
    @property
    def count_towards_summary(self):
        raise AssertionError('quiet footer read a deselection it does not render')


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    manager = config.pluginmanager
    reporter = manager.get_plugin('terminalreporter')
    mode = os.environ['FOOTER_MODE']
    if mode == 'instance':
        reporter.summary_stats = MethodType(render, reporter)
    elif mode in ('class', 'delegating'):
        manager.unregister(reporter)
        replacement = Replacement if mode == 'class' else Delegating
        manager.register(replacement(config), 'terminalreporter')


def pytest_terminal_summary(terminalreporter):
    if os.environ['FOOTER_MODE'] in ('builtin', 'delegating'):
        terminalreporter.stats['deselected'] = [UnreadDeselection()]
""",
    )
    arguments = ("--collect-only", "-qq", "-k", "keep", "test_case.py")
    env = {"FOOTER_MODE": mode}
    stock = project.run_pytest(*arguments, env=env, load_xdist=False).expect(0)
    native = project.run_vfy(
        "test", "--engine=native", "--no-cov", "--workers=2", *arguments, env=env
    ).expect(0)
    expected = ["2/3 tests collected (1 deselected)"] if mode in ("class", "instance") else []
    for result in (stock, native):
        assert [
            line for line in result.stdout.splitlines() if "tests collected" in line
        ] == expected


@pytest.mark.parametrize("workers", [1, 2])
def test_reporter_collection_count_tracks_live_item_reports(tmp_path: Path, workers: int) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_a.py",
        """import pytest

@pytest.mark.parametrize('value', [1, 2])
def test_keep(value):
    raise AssertionError('collection only')

def test_omit():
    raise AssertionError('collection only')

class TestNested:
    def test_other(self):
        raise AssertionError('collection only')
""",
    )
    project.write(
        "test_b.py", "def test_keep_other():\n    raise AssertionError('collection only')\n"
    )
    project.write(
        "conftest.py",
        """import json
from pathlib import Path

import pytest

events = []

def observed_count():
    return getattr(reporter, '_numcollected', None)

def pytest_sessionstart(session):
    global reporter
    reporter = session.config.pluginmanager.getplugin('terminalreporter')
    events.append(['start', observed_count()])

@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collectreport(report):
    if report.nodeid == 'test_a.py':
        report.result = [node for node in report.result if node.name != 'test_omit']
    before = observed_count()
    result = yield
    if report.nodeid.startswith(('test_a.py', 'test_b.py')):
        events.append([report.nodeid, before, observed_count()])
    return result

def pytest_collection_finish(session):
    events.append(['finish', observed_count(), len(session.items)])
    Path('collection-count.json').write_text(json.dumps(events))
""",
    )
    stock = project.run_pytest("--collect-only", "-q", "-k", "keep", load_xdist=False)
    stock.expect(0)
    receipt = project.root / "collection-count.json"
    observed = json.loads(receipt.read_text())
    assert observed == [
        ["start", 0],
        ["test_a.py::TestNested", 0, 1],
        ["test_a.py", 1, 3],
        ["test_b.py", 3, 4],
        ["finish", 4, 3],
    ]
    receipt.unlink()
    native = project.run_vfy(
        "test",
        "--engine=native",
        "--no-cov",
        f"--workers={workers}",
        "--collect-only",
        "-q",
        "-k",
        "keep",
    )
    native.expect(0)
    assert json.loads(receipt.read_text()) == observed


@pytest.mark.parametrize("engine", ["stock", "native"])
@pytest.mark.parametrize("custom", [False, True])
def test_collection_ids_precede_live_summary_and_unconfigure(
    tmp_path: Path, engine: str, custom: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_value.py", "def test_value():\n    raise AssertionError('must not run')\n")
    if custom:
        project.write(
            "conftest.py",
            """import json
from pathlib import Path
import pytest

events = []
@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    events.append('finish before')
    result = yield
    events.append('finish after')
    print('USER-FINISH-AFTER')
    return result

def pytest_terminal_summary(terminalreporter):
    events.append('summary')
    terminalreporter.write_line('USER-SUMMARY')
    terminalreporter.write_line('')

def pytest_unconfigure(config):
    events.append('unconfigure')
    print('USER-UNCONFIGURE')
    Path('events.json').write_text(json.dumps(events))
""",
        )
    result = _collect(project, engine)
    lines = result.stdout.splitlines()
    nodeid = "test_value.py::test_value"
    assert lines.count(nodeid) == 1
    assert lines[0] == nodeid
    if custom:
        assert json.loads((project.root / "events.json").read_text()) == [
            "finish before",
            "summary",
            "finish after",
            "unconfigure",
        ]
        assert lines.index(nodeid) < lines.index("USER-SUMMARY")
        assert lines.index("USER-SUMMARY") < lines.index("USER-FINISH-AFTER")
        assert lines.index("USER-FINISH-AFTER") < lines.index("USER-UNCONFIGURE")
        assert "USER-SUMMARY\n\n" in result.stdout
        if engine == "native":
            assert _without_duration(result.stdout) == (
                nodeid + "\n\nUSER-SUMMARY\n\n1 test collected in <duration>\n"
                "USER-FINISH-AFTER\nUSER-UNCONFIGURE\n"
            )
    elif engine == "native":
        assert _without_duration(result.stdout) == nodeid + "\n\n1 test collected in <duration>\n"


@pytest.mark.parametrize("engine", ["stock", "native"])
def test_blocked_terminal_keeps_only_user_collection_output(tmp_path: Path, engine: str) -> None:
    project = VfyProject(tmp_path)
    project.write("test_value.py", "def test_value(): pass\n")
    project.write(
        "conftest.py",
        "def pytest_collection_finish(session):\n    print('USER-COLLECTION')\n",
    )
    result = project.run_python(
        "-B",
        "-m",
        "pytest" if engine == "stock" else "vfy.independent.entry",
        "--collect-only",
        "-p",
        "no:terminal",
        env={"PYTHONDONTWRITEBYTECODE": "1"},
    )
    result.expect(0)
    assert result.stdout == "USER-COLLECTION\n"


def test_collection_finish_report_matches_pytest(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_value.py", "def test_value(): pass\n")
    project.write(
        "conftest.py",
        """import json
from pathlib import Path
import pytest

events = []

@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session):
    events.append('collection finished')

@pytest.hookimpl(tryfirst=True)
def pytest_report_collectionfinish(config, start_path, items):
    events.append(['report', start_path == Path.cwd(),
                   config is items[0].config, [item.nodeid for item in items]])
    return ['REPORT-LIST-1', 'REPORT-LIST-2']

@pytest.hookimpl(trylast=True, specname='pytest_report_collectionfinish')
def pytest_report_collectionfinish_string():
    return 'REPORT-STRING'

def pytest_unconfigure():
    Path('events.json').write_text(json.dumps(events))
""",
    )
    outputs = []
    for engine in ("stock", "native"):
        result = (
            project.run_python("-B", "-m", "pytest", "-q", "--collect-only")
            if engine == "stock"
            else project.run_vfy(
                "test", "--engine=native", "--no-cov", "--workers=1", "-q", "--collect-only"
            )
        )
        result.expect(0)
        events = json.loads((project.root / "events.json").read_text())
        assert events == [
            "collection finished",
            ["report", True, True, ["test_value.py::test_value"]],
        ]
        outputs.append([line for line in result.stdout.splitlines() if line.startswith("REPORT-")])
    assert outputs == [["REPORT-STRING", "REPORT-LIST-1", "REPORT-LIST-2"]] * 2


@pytest.mark.parametrize("engine", ["stock", "native"])
def test_empty_quiet_collection_matches_stock_separator(tmp_path: Path, engine: str) -> None:
    project = VfyProject(tmp_path)
    # Quiet mode prints a blank separator before the summary; default verbosity prints the header.
    result = _collect(project, engine, expected_status=5)
    assert _without_duration(result.stdout) == "\nno tests collected in <duration>\n"


def test_two_collection_workers_replay_user_output_but_emit_ids_once(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    for name in ("one", "two"):
        project.write(f"test_{name}.py", f"def test_{name}(): pass\n")
    project.write(
        "conftest.py",
        """import os

def pytest_collection_finish(session):
    print(f'USER-COLLECTION:{os.getpid()}')

def pytest_terminal_summary(terminalreporter):
    terminalreporter.write_line(f'USER-SUMMARY:{os.getpid()}')

def pytest_unconfigure(config):
    print(f'USER-UNCONFIGURE:{os.getpid()}')
""",
    )
    result = _collect(project, "independent", "--workers=2", "-s")
    lines = result.stdout.splitlines()
    ids = ["test_one.py::test_one", "test_two.py::test_two"]
    for nodeid in ids:
        assert lines.count(nodeid) == 1
    assert lines.index(ids[0]) < lines.index(ids[1])
    child_pids = [line.split(":")[1] for line in lines if line.startswith("USER-COLLECTION:")]
    assert len(child_pids) == len(set(child_pids)) == 2
    summaries = [line.split(":")[1] for line in lines if line.startswith("USER-SUMMARY:")]
    assert len(summaries) == len(set(summaries)) == 3
    controller = set(summaries) - set(child_pids)
    assert len(controller) == 1
    parent = controller.pop()
    assert lines.index(ids[1]) < lines.index(f"USER-SUMMARY:{parent}")
    assert lines.index(f"USER-SUMMARY:{parent}") < lines.index(f"USER-UNCONFIGURE:{parent}")
    collected = [
        index
        for index, line in enumerate(lines)
        if re.fullmatch(r"2 tests collected in \S+s", line)
    ]
    assert len(collected) == 1
    assert collected[0] < lines.index(f"USER-UNCONFIGURE:{parent}")
    for child in child_pids:
        assert lines.count(f"USER-SUMMARY:{child}") == 1
        assert lines.count(f"USER-UNCONFIGURE:{child}") == 1


@pytest.mark.parametrize(
    ("options", "expected", "status"),
    [
        ((), ["test_a.py::test_a", "test_a.py::test_b", "test_z.py::test_z"], 0),
        (("-q",), ["test_a.py: 2", "test_z.py: 1"], 0),
        (("-qq",), ["test_a.py: 2", "test_z.py: 1"], 0),
        (("-o", "verbosity_test_cases=-2"), ["test_a.py: 2", "test_z.py: 1"], 0),
        (("-q", "-k", "test_z"), ["test_z.py: 1"], 0),
        (("-q", "-k", "nomatch"), [], 5),
    ],
)
def test_quiet_collect_only_grouping_matches_stock(
    tmp_path: Path, options: tuple[str, ...], expected: list[str], status: int
) -> None:
    project = VfyProject(tmp_path)
    project.write("test_a.py", "def test_a(): pass\ndef test_b(): pass\n")
    project.write("test_z.py", "def test_z(): pass\n")
    outputs = []
    for engine in ("stock", "native"):
        result = _collect(project, engine, *options, expected_status=status)
        outputs.append([line for line in result.stdout.splitlines() if line.startswith("test_")])
    assert outputs == [expected, expected]


def test_parallel_quiet_collection_groups_match_stock(tmp_path: Path) -> None:
    project = VfyProject(tmp_path)
    project.write("test_a.py", "def test_a(): pass\ndef test_b(): pass\n")
    project.write("test_z.py", "def test_z(): pass\n")
    stock = _collect(project, "stock", "-q")
    parallel = _collect(project, "independent", "-q", "--workers=2")

    def selected(result: CommandResult) -> list[str]:
        return [line for line in result.stdout.splitlines() if line.startswith("test_")]

    assert selected(stock) == selected(parallel) == ["test_a.py: 2", "test_z.py: 1"]
