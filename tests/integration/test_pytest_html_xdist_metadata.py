"""Exercise HTML metadata through the real pytest-xdist worker lifecycle."""

from __future__ import annotations

import json
import re
from html import unescape
from pathlib import Path
from textwrap import dedent
from typing import cast

import pytest

from tests.support.platforms import requires_native_pytest
from tests.support.vfy_project import CommandResult, VfyProject


def _run_html(project: VfyProject, route: str, *options: str) -> CommandResult:
    arguments = (
        "-p",
        "xdist.plugin",
        "--numprocesses=2",
        "--dist=each",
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


def _environment(document: str, route: str) -> dict[str, object]:
    if route == "reference":
        blob = re.search(r'data-jsonblob="([^"]+)"', document)
        assert blob is not None
        environment: object = json.loads(unescape(blob[1]))["environment"]
        assert isinstance(environment, dict)
        return cast("dict[str, object]", environment)
    return {
        unescape(key): unescape(value)
        for key, value in re.findall(r"<tr><th>([^<]+)</th><td>([^<]*)</td></tr>", document)
    }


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
            from {html_module} import extras as html_extras

            def test_metadata(worker_id, metadata, extras):
                metadata[f'Runtime worker {{worker_id}}'] = 'seen'
                metadata['Collision'] = worker_id
                metadata['Final override'] = 'worker-value'
                metadata['TOKEN'] = 'worker-token-value'
                attachment = f'attachment-{{worker_id}}'
                extras.append(html_extras.text(attachment, name=attachment))
            """),
    )

    options = ("-o", "generate_report_on_test=true") if streaming else ()
    _run_html(project, route, "--metadata", "TOKEN", "configured-token-value", *options).expect(0)
    order = (tmp_path / "worker-order").read_text(encoding="utf-8").splitlines()
    assert sorted(order) == ["gw0", "gw1"]
    document = (tmp_path / "report.html").read_text(encoding="utf-8")
    environment = _environment(document, route)
    for worker in order:
        assert environment[f"Runtime worker {worker}"] == "seen"
        assert environment[f"Finished worker {worker}"] == "finished"
        assert f"attachment-{worker}" in document
    assert environment["Collision"] == order[-1]
    assert environment["Controller only"] == "controller-only"
    assert environment["Final override"] == "controller-finished"
    if route != "reference":
        assert environment["TOKEN"] == "••••••"
        assert "configured-token-value" not in document
        assert "worker-token-value" not in document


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

    _run_html(project, route, "--max-worker-restart=0").expect(1)
    document = (tmp_path / "report.html").read_text(encoding="utf-8")
    environment = _environment(document, route)
    assert environment["Runtime worker gw1"] == "seen"
    assert "Runtime worker gw0" not in environment
