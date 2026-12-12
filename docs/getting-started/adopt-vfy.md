# Adopt vfy in an existing project

Add vfy to a project that uses pytest with pytest-cov or Coverage.py, then
compare test execution and coverage in separate runs. Start from the project
root on Linux or macOS with CPython 3.12 or later. The examples use uv and the
`tests` directory. Use the same checkout, interpreter, test dependencies, and
services for each comparison.

## Add vfy to a supported test environment

For a library that supports Python versions below 3.12, mark the development
dependency so uv can resolve it alongside the library’s existing
`requires-python` range. Select a supported interpreter for the vfy job.

```console
uv add --dev --python 3.12 "vfy; python_version >= '3.12'"
uv run --python 3.12 vfy --version
```

Keep the existing jobs that test older Python versions. If you already require
Python 3.12 or newer, use `uv add --dev vfy`. For a pip-managed test
environment, add `vfy; python_version >= "3.12"` to your test requirements and
run the examples without `uv run --python 3.12` in a supported environment.
If your test matrix includes other operating systems, add a `sys_platform`
marker for Linux and macOS or use a dependency group installed only by the vfy
job.

## Compare test execution

Start by keeping pytest 9.1 or newer and your test plug-ins in the environment.
Both commands below use installed pytest for collection and execution.
`vfy test` uses vfy's asyncio, HTML, and metadata adapters on this route.
If your workflow requires those installed plug-ins, start with the
[coverage comparison under pytest](#compare-coverage-under-pytest).

The examples clear inherited pytest arguments with `PYTEST_ADDOPTS=` and
`-o addopts=`. Copy the test selectors, plug-in options, and other settings
from your usual command and both sources of inherited options into each run.
Omit the inherited coverage flags. If you request file reports such as JUnit
XML, give each command its own output paths.

<!-- doc-test: compare-runners -->
```console
PYTEST_ADDOPTS= uv run --python 3.12 pytest -o addopts= tests -v
PYTEST_ADDOPTS= uv run --python 3.12 vfy test --engine=pytest --workers=1 --no-cov --no-replay --history=.vfy-adoption/pytest-history.sqlite3 -o addopts= tests -v
```

Compare collected test IDs, outcomes, exit statuses, and the behavior your
fixtures and plug-ins provide. The example compares serial runs. For
pytest-xdist, replace `--workers=1` with `--numprocesses=N` and use the same
worker count and scheduler in both runs. Keep the runner comparison alongside
your existing coverage job.

### Try the native engine

Check your suite's hooks and plug-ins before trying vfy's default engine.
[Suite compatibility](../guides/native-adoption.md#check-your-suite).

<!-- doc-test: compare-native-runner -->
```console
PYTEST_ADDOPTS= uv run --python 3.12 vfy test --engine=native --workers=1 --no-cov --no-replay --history=.vfy-adoption/native-history.sqlite3 -o addopts= tests -v
```

Use the same selectors and check native outcomes against the pytest baseline.
To keep installed pytest for collection and try vfy's execution, use
`--engine=pytest-native`. Check the plug-in and hook scope for that route.
[Execution engines](../about/pytest.md#select-an-execution-engine).

## Compare coverage under pytest

Run the same tests under pytest with each collector. If your coverage
configuration defines the source roots, use bare `--cov` to keep them. Carry
over the existing branch mode and other coverage settings. Pass a custom
configuration path with `--cov-config` for the plug-ins and `--rcfile` for
the coverage commands. This example uses pytest-cov 7.1, a 93% threshold, and
zero decimal places. Set the threshold and precision explicitly on both
commands, including when they come from coverage configuration in your current
job.

Store comparison databases and reports in a directory separate from your
existing job's data. Use a distinct database and report path for each run.
Clear inherited options as above, then reapply report options with the new paths.

<!-- doc-test: prepare-coverage-directories -->
```console
mkdir -p .vfy-adoption
```

<!-- doc-test: compare-collectors -->
```console
PYTEST_ADDOPTS= COVERAGE_FILE=.vfy-adoption/pytest-cov.data uv run --python 3.12 pytest -o addopts= -p pytest_cov --cov --cov-report=term-missing --cov-report=xml:.vfy-adoption/pytest-cov.xml --cov-fail-under=93 --cov-precision=0 tests -v
PYTEST_ADDOPTS= COVERAGE_FILE=.vfy-adoption/vfy.data uv run --python 3.12 pytest -o addopts= -p no:pytest_cov -p vfy.pytest_plugin --cov --cov-report=term-missing --cov-report=xml:.vfy-adoption/vfy.xml --cov-fail-under=93 --cov-precision=0 tests -v
```

### Match per-test coverage with two workers

With no context configuration, the collector comparison above records global
coverage.

Coverage-enabled `vfy test` supplies `--cov-context=test` by default. To compare
it with pytest-cov, request test contexts on both commands. vfy uses those
contexts for [test selection and reachability](../guides/test-selection.md).

This example uses branch coverage and requires `vfy[pytest]` and pytest-xdist.
Keep the source filters and other coverage settings the same. See
[supported versions](../about/compatibility.md#versions).

<!-- doc-test: compare-test-contexts -->
```console
PYTEST_ADDOPTS= COVERAGE_FILE=.vfy-adoption/pytest-cov-contexts.data uv run --python 3.12 pytest -o addopts= -p pytest_cov -p xdist -n 2 --dist=load --cov --cov-branch --cov-context=test --cov-report=json:.vfy-adoption/pytest-cov-contexts.json tests -v
PYTEST_ADDOPTS= COVERAGE_FILE=.vfy-adoption/vfy-contexts.data uv run --python 3.12 vfy test --engine=pytest-native --no-replay --history=.vfy-adoption/vfy-history.sqlite3 -o addopts= -p xdist --numprocesses=2 --dist=load --cov --cov-branch --cov-context=test --cov-report=json:.vfy-adoption/vfy-contexts.json tests -v
```

With xdist in vfy 0.0.4, coverage from `--engine=pytest` or the vfy plug-in
under direct pytest can miss lines executed during initial imports of measured
`conftest.py` files. On a 408-case SQLparse 0.6.1 run with two xdist workers,
both routes missed 11 lines in `tests/conftest.py`. The displayed total went
from 89% with pytest-cov to 88%. The `pytest-native` route above matched
pytest-cov on that selection. Compare your own measured `conftest.py` files
and threshold before switching CI. [Check the coverage gate](#check-the-coverage-gate).

The schema-7 SQLite database stores lines or arcs by file and context. A line
or arc reached by many tests can contribute data to many contexts, so the
database can grow even when overall coverage agrees. To compare overall
coverage, use reports that combine all contexts. To compare database sizes or
save times for the same work, match context settings as well as measured code
and branch mode.

Use `coverage json --show-contexts --data-file=PATH -o REPORT` on each saved
database to compare the contexts recorded for each line. To compare arcs for
one context, select its exact label through the
[`CoverageData` API](../reference/python-api.md#coveragedata).

### Compare Coverage.py commands

If your current job uses `coverage run -m pytest`, compare these commands
with the same configuration and pytest options. If your job combines shards
before reporting, run its combine step with each run's `--data-file`. The XML
commands export the reports, and the next section checks the coverage gate.

<!-- doc-test: compare-coverage-commands -->
```console
PYTEST_ADDOPTS= uv run --python 3.12 coverage run --data-file=.vfy-adoption/coverage-py.data -m pytest -o addopts= tests -v
PYTEST_ADDOPTS= uv run --python 3.12 vfy coverage run --data-file=.vfy-adoption/vfy-run.data -m pytest -o addopts= tests -v
uv run --python 3.12 coverage xml --data-file=.vfy-adoption/coverage-py.data --fail-under=0 -o .vfy-adoption/coverage-py.xml
uv run --python 3.12 vfy coverage xml --data-file=.vfy-adoption/vfy-run.data --fail-under=0 -o .vfy-adoption/vfy-run.xml
```

## Check the coverage gate

Compare the measured files, missing lines and branches, report totals, and
pass or fail status at your CI threshold. Check each exported report with the
service that consumes it.

Use the pinned Coverage.py version from your existing job to report on both
databases. Then run the vfy reporter on the same candidate database. Keep the
report configuration, precision, and threshold the same and record both
reporter versions. For the `coverage run` comparison, use
`.vfy-adoption/coverage-py.data` and `.vfy-adoption/vfy-run.data`.

<!-- doc-test: compare-reporters -->
```console
uv run --python 3.12 coverage report --data-file=.vfy-adoption/pytest-cov.data --fail-under=93 --precision=0 --show-missing
uv run --python 3.12 coverage report --data-file=.vfy-adoption/vfy.data --fail-under=93 --precision=0 --show-missing
uv run --python 3.12 vfy coverage report --data-file=.vfy-adoption/vfy.data --fail-under=93 --precision=0 --show-missing
```

The first two commands show how the collected data affects the report. The
last two show whether reporting alone changes the result. Each standalone
report exits with status 2 below the threshold.

## Switch CI one change at a time

Keep the existing required jobs while you check the comparison results. You
can switch only the collector by using the vfy coverage plug-in under pytest,
or add `vfy test --no-cov` for test execution while the original coverage job
continues to run. If you want a single `vfy test` job for both, compare the
combined run against your existing CI job before making it required.

Use the [CI recipes](../guides/ci.md) for full-suite runs and artifact uploads.
To revert a change, restore the original job command, plug-in flags, and
artifact paths. Keep the original pytest-cov dependency and lockfile entries
until you finish the comparison.
