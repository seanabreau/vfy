"""Exercise HTML metadata through the real pytest-xdist worker lifecycle."""

from __future__ import annotations

import base64
import json
import re
import xml.etree.ElementTree as ET
from html import unescape
from pathlib import Path
from textwrap import dedent
from typing import cast

import pytest

from tests.support.platforms import requires_native_pytest
from tests.support.vfy_project import CommandResult, VfyProject


def _run_html(project: VfyProject, route: str, *options: str, dist: str) -> CommandResult:
    arguments = (
        "-p",
        "xdist.plugin",
        "--numprocesses=2",
        f"--dist={dist}",
        "--html=report.html",
        "--self-contained-html",
        "-q",
        *options,
    )
    if route == "pytest-native":
        return project.run_vfy("test", "--engine=pytest-native", "--no-cov", *arguments)
    if route == "reference":
        return project.run_pytest(
            "-p",
            "pytest_metadata.plugin",
            "-p",
            "pytest_html.plugin",
            "-p",
            "pytest_html.fixtures",
            *arguments,
            load_xdist=False,
        )
    return project.run_pytest("-p", "vfy.pytest_reporting", *arguments, load_xdist=False)


def _reference_data(document: str) -> dict[str, object]:
    blob = re.search(r'data-jsonblob="([^"]+)"', document)
    assert blob is not None
    return cast("dict[str, object]", json.loads(unescape(blob[1])))


def _environment(document: str, route: str) -> dict[str, object]:
    if route == "reference":
        environment = _reference_data(document)["environment"]
        assert isinstance(environment, dict)
        return cast("dict[str, object]", environment)
    return {
        unescape(key): unescape(value)
        for key, value in re.findall(r"<tr><th>([^<]+)</th><td>([^<]*)</td></tr>", document)
    }


def _attachment_rows(document: str, route: str) -> list[tuple[str, str, str]]:
    attachments: list[tuple[str, str, str]] = []
    if route == "reference":
        tests = _reference_data(document)["tests"]
        assert isinstance(tests, dict)
        for nodeid, rows in tests.items():
            for row in rows:
                assert row["result"] == "Passed"
                [extra] = row["extras"]
                prefix, _, encoded = extra["content"].partition(",")
                assert prefix == "data:text/plain;charset=utf-8;base64"
                payload = base64.b64decode(encoded, validate=True).decode("utf-8")
                attachments.append((nodeid, extra["name"], payload))
        return sorted(attachments)

    for nodeid, details in re.findall(
        r'<tr><td class="Passed">Passed</td><td>(.*?)</td><td>[^<]*</td><td>(.*?)</td></tr>',
        document,
        re.DOTALL,
    ):
        extra = re.fullmatch(
            r"<details><summary>(.*?)</summary><pre>(.*?)</pre></details>", details
        )
        assert extra is not None, (nodeid, details)
        attachments.append((unescape(nodeid), unescape(extra[1]), unescape(extra[2])))
    return sorted(attachments)


@pytest.mark.parametrize(
    "route", ["reference", "direct", pytest.param("pytest-native", marks=requires_native_pytest)]
)
@pytest.mark.parametrize("streaming", [False, True])
def test_xdist_html_merges_worker_metadata(tmp_path: Path, route: str, streaming: bool) -> None:
    project = VfyProject(tmp_path)
    metadata_module = "pytest_metadata.plugin" if route == "reference" else "vfy.pytest_metadata"
    html_module = "pytest_html" if route == "reference" else "vfy.pytest_html"
    project.write("pytest.ini", "[pytest]\nenvironment_table_redact_list = ^TOKEN$\n")
    project.write(
        "conftest.py",
        dedent(f"""\
            from pathlib import Path

            import pytest
            from {metadata_module} import metadata_key

            def pytest_configure(config):
                if not hasattr(config, 'workerinput'):
                    config.stash[metadata_key].update({{
                        'Controller only': 'controller-only',
                        'Collision': 'controller-configured',
                    }})

            def pytest_testnodedown(node, error):
                assert error is None
                with Path('worker-order').open('a', encoding='utf-8') as stream:
                    print(node.gateway.id, file=stream)

            def pytest_sessionfinish(session):
                config = session.config
                if not hasattr(config, 'workerinput'):
                    config.stash[metadata_key]['Final override'] = 'controller-finished'

            @pytest.hookimpl(wrapper=True, trylast=True, specname='pytest_sessionfinish')
            def pytest_add_finishing_worker_metadata(session):
                result = yield
                config = session.config
                if hasattr(config, 'workerinput'):
                    worker = config.workerinput['workerid']
                    config.stash[metadata_key][f'Finished worker {{worker}}'] = 'finished'
                return result
            """),
    )
    project.write(
        "test_metadata.py",
        dedent(f"""\
            import pytest
            from {html_module} import extras as html_extras

            @pytest.mark.parametrize('case', ['first', 'second'])
            def test_metadata(case, worker_id, metadata, extras):
                metadata[f'Runtime worker {{worker_id}}'] = case
                metadata['Collision'] = worker_id
                metadata['Final override'] = 'worker-value'
                metadata['TOKEN'] = 'worker-token-value'
                name = f'attachment-{{worker_id}}'
                extras.append(html_extras.text(f'payload-{{worker_id}}', name=name))
            """),
    )

    # With two items and two workers, xdist's load scheduler gives each worker one item.
    # pytest-html 4.2.0 groups phases by node ID, so overlapping each-mode reports can
    # publish the same worker's attachment twice. Load mode gives the rows distinct IDs.
    options = ("-o", "generate_report_on_test=true") if streaming else ()
    _run_html(
        project, route, "--metadata", "TOKEN", "configured-token-value", *options, dist="load"
    ).expect(0)
    order = (tmp_path / "worker-order").read_text(encoding="utf-8").splitlines()
    assert sorted(order) == ["gw0", "gw1"]
    document = (tmp_path / "report.html").read_text(encoding="utf-8")
    environment = _environment(document, route)
    cases = {worker: environment[f"Runtime worker {worker}"] for worker in order}
    assert set(cases.values()) == {"first", "second"}
    for worker in order:
        assert environment[f"Finished worker {worker}"] == "finished"
    assert _attachment_rows(document, route) == sorted(
        (
            f"test_metadata.py::test_metadata[{cases[worker]}]",
            f"attachment-{worker}",
            f"payload-{worker}",
        )
        for worker in order
    )
    assert environment["Collision"] == order[-1]
    assert environment["Controller only"] == "controller-only"
    assert environment["Final override"] == "controller-finished"
    if route != "reference":
        assert environment["TOKEN"] == "••••••"
        assert "configured-token-value" not in document
        assert "worker-token-value" not in document


@pytest.mark.parametrize(
    "route", ["direct", pytest.param("pytest-native", marks=requires_native_pytest)]
)
@pytest.mark.parametrize("streaming", [False, True])
def test_xdist_html_keeps_each_workers_attachment(
    tmp_path: Path, route: str, streaming: bool
) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "conftest.py",
        dedent("""\
            from pathlib import Path

            import pytest

            @pytest.hookimpl(tryfirst=True)
            def pytest_sessionfinish(session):
                config = session.config
                if not hasattr(config, 'workerinput') and config.getini('generate_report_on_test'):
                    Path('streamed.html').write_bytes(Path('report.html').read_bytes())
            """),
    )
    project.write(
        "test_attachment.py",
        dedent("""\
            from vfy.pytest_html import extras as html_extras

            def test_attachment(worker_id, extras):
                name = f'attachment-{worker_id}'
                extras.append(html_extras.text(f'payload-{worker_id}', name=name))
            """),
    )

    options = ("-o", "generate_report_on_test=true") if streaming else ()
    _run_html(project, route, *options, dist="each").expect(0)
    expected = [
        ("test_attachment.py::test_attachment", f"attachment-{worker}", f"payload-{worker}")
        for worker in ("gw0", "gw1")
    ]
    if streaming:
        streamed = (tmp_path / "streamed.html").read_text(encoding="utf-8")
        assert _attachment_rows(streamed, route) == expected
    document = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert _attachment_rows(document, route) == expected


@pytest.mark.parametrize(
    "route", ["reference", pytest.param("pytest-native", marks=requires_native_pytest)]
)
def test_xdist_html_keeps_metadata_from_surviving_worker(tmp_path: Path, route: str) -> None:
    project = VfyProject(tmp_path)
    project.write(
        "test_metadata.py",
        dedent("""\
            import os

            def test_metadata(worker_id, metadata):
                metadata[f'Runtime worker {worker_id}'] = 'seen'
                if worker_id == 'gw0':
                    os._exit(3)
            """),
    )

    _run_html(project, route, "--max-worker-restart=0", dist="each").expect(1)
    document = (tmp_path / "report.html").read_text(encoding="utf-8")
    environment = _environment(document, route)
    assert environment["Runtime worker gw1"] == "seen"
    assert "Runtime worker gw0" not in environment


@requires_native_pytest
def test_xdist_invalid_html_attachment_fails_the_controller(tmp_path: Path) -> None:
    projects = {route: VfyProject(tmp_path / route) for route in ("reference", "pytest-native")}
    for project in projects.values():
        project.write(
            "test_invalid.py",
            "from pathlib import Path\n"
            "import pytest\n"
            "@pytest.fixture\n"
            "def finalized():\n"
            "    yield\n"
            "    Path('fixture-finalized').touch()\n"
            "def test_invalid(extras, finalized):\n"
            "    extras.append({'kind': 'text', 'name': 'invalid-attachment'})\n",
        )
        project.write(
            "conftest.py",
            "from pathlib import Path\n"
            "def pytest_sessionfinish(session, exitstatus):\n"
            "    if not hasattr(session.config, 'workerinput'):\n"
            "        Path('session-status').write_text(str(int(exitstatus)))\n",
        )
    reference = _run_html(projects["reference"], "reference", "--junitxml=results.xml", dist="load")
    native = _run_html(
        projects["pytest-native"], "pytest-native", "--junitxml=results.xml", dist="load"
    )
    reference.expect(pytest.ExitCode.INTERNAL_ERROR)
    native.expect(reference.returncode)
    assert "KeyError: 'content'" in reference.stdout
    assert "HTML attachment has no content" in native.stdout
    for route, project in projects.items():
        assert (project.root / "session-status").read_text() == "3"
        assert (project.root / "fixture-finalized").is_file()
        errors = ET.parse(project.root / "results.xml").findall(".//testcase/error")
        assert len(errors) == 1
        assert errors[0].get("message") == "internal error"
        expected = (
            "KeyError: 'content'" if route == "reference" else "HTML attachment has no content"
        )
        assert expected in (errors[0].text or "")
