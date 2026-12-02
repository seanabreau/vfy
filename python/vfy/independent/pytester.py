"""Pytester fixtures for independently executed test projects."""

from __future__ import annotations

import fnmatch
import importlib
import os
import re
import subprocess
import sys
import textwrap
import time
import traceback
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast, override

from .facade import ExitCode, fail, fixture
from .legacy_path import LegacyPath

if TYPE_CHECKING:
    from types import ModuleType
    from typing import IO

    from vfy._pytest_native import NativeIndependentRequest, NativeParsedConfiguration

    from .helpers import MonkeyPatch, TempPathFactory
    from .protocol import Config, Item, Parser, PluginManager


def pytest_addoption(parser: Parser) -> None:
    parser.addoption("--runpytest", default="inprocess", choices=("inprocess", "subprocess"))
    parser.addini("pytester_example_dir", help="Directory to take the pytester example files from")


class LineMatcher:
    def __init__(self, lines: list[str]) -> None:
        self.lines = lines

    @override
    def __str__(self) -> str:
        return "\n".join(self.lines)

    def str(self) -> str:
        return str(self)

    def fnmatch_lines(self, lines2: Sequence[str], *, consecutive: bool = False) -> None:
        self._match_lines(lines2, fnmatch.fnmatch, "fnmatch", consecutive=consecutive)

    def fnmatch_lines_random(self, lines2: Sequence[str]) -> None:
        patterns = (
            textwrap.dedent(lines2).strip().splitlines() if isinstance(lines2, str) else lines2
        )
        matches = []
        for pattern in patterns:
            if any(line == pattern or fnmatch.fnmatch(line, pattern) for line in self.lines):
                matches.append(f"matched:  {pattern!r}")
            else:
                fail("\n".join([*matches, f"line {pattern!r} not found in output"]))

    def re_match_lines(self, lines2: Sequence[str], *, consecutive: bool = False) -> None:
        self._match_lines(
            lines2,
            lambda line, pattern: re.match(pattern, line) is not None,
            "re.match",
            consecutive=consecutive,
        )

    def _match_lines(
        self,
        lines2: Sequence[str],
        match: Callable[[str, str], bool],
        nickname: str,
        *,
        consecutive: bool,
    ) -> None:
        if not isinstance(lines2, Sequence):
            raise TypeError(f"invalid type for lines2: {type(lines2).__name__}")
        patterns = (
            textwrap.dedent(lines2).strip().splitlines() if isinstance(lines2, str) else lines2
        )
        remaining = iter(self.lines)
        log: list[str] = []
        width = len(nickname) + 1
        started = False
        for pattern in patterns:
            unmatched = False
            for line in remaining:
                if pattern == line:
                    log.append(f"exact match: {pattern!r}")
                    started = True
                    break
                if match(line, pattern):
                    log.append(f"{nickname}: {pattern!r}")
                    log.append(f"{'with:':>{width}} {line!r}")
                    started = True
                    break
                if consecutive and started:
                    log.append(f"no consecutive match: {pattern!r}")
                    log.append(f"{'with:':>{width}} {line!r}")
                    fail("\n".join(log))
                if not unmatched:
                    log.append(f"{'nomatch:':>{width}} {pattern!r}")
                    unmatched = True
                log.append(f"{'and:':>{width}} {line!r}")
            else:
                log.append(f"remains unmatched: {pattern!r}")
                fail("\n".join(log))


class RunResult:
    reprec: HookRecorder

    def __init__(self, ret: int, out: list[str], err: list[str], duration: float) -> None:
        self.ret = _exit_code(ret)
        self.outlines = out
        self.errlines = err
        self.stdout = LineMatcher(out)
        self.stderr = LineMatcher(err)
        self.duration = duration

    def parseoutcomes(self) -> dict[str, int]:
        for line in reversed(self.outlines):
            if re.search(r"\d+\.\d\ds", line):
                outcomes = {noun: int(count) for count, noun in re.findall(r"(\d+) (\w+)", line)}
                return {
                    {"warning": "warnings", "error": "errors"}.get(k, k): v
                    for k, v in outcomes.items()
                }
        raise ValueError("Pytest terminal summary report not found")

    def assert_outcomes(
        self,
        passed: int = 0,
        skipped: int = 0,
        failed: int = 0,
        errors: int = 0,
        xpassed: int = 0,
        xfailed: int = 0,
        warnings: int | None = None,
        deselected: int | None = None,
    ) -> None:
        actual = self.parseoutcomes()
        for key, expected in {
            "passed": passed,
            "skipped": skipped,
            "failed": failed,
            "errors": errors,
            "xpassed": xpassed,
            "xfailed": xfailed,
            "warnings": warnings,
            "deselected": deselected,
        }.items():
            if expected is not None:
                assert actual.get(key, 0) == expected, (key, expected, actual)


class RecordedHookCall:
    def __init__(self, name: str, kwargs: dict[str, object]) -> None:
        vars(self).update(kwargs)
        self._name = name


class HookRecorder:
    def __init__(self, pluginmanager: PluginManager | None = None) -> None:
        self.calls: list[RecordedHookCall] = []
        self.ret: ExitCode | int | None = None
        self._undo_wrapping = (
            None
            if pluginmanager is None
            else pluginmanager.add_hookcall_monitoring(self._record, self._after)
        )

    def _record(self, name: str, _methods: object, kwargs: dict[str, object]) -> None:
        self.calls.append(RecordedHookCall(name, kwargs))

    @staticmethod
    def _after(_outcome: object, _name: str, _methods: object, _kwargs: object) -> None:
        pass

    def finish_recording(self) -> None:
        if self._undo_wrapping is not None:
            self._undo_wrapping()
            self._undo_wrapping = None

    def getcalls(self, names: str | Iterable[str]) -> list[RecordedHookCall]:
        expected = frozenset(names.split() if isinstance(names, str) else names)
        return [call for call in self.calls if call._name in expected]

    def getcall(self, name: str) -> RecordedHookCall:
        calls = self.getcalls(name)
        assert len(calls) == 1, (name, calls)
        return calls[0]


def _exit_code(status: int) -> ExitCode | int:
    try:
        return ExitCode(status)
    except ValueError:
        return status


def _restore_modules(modules: dict[str, ModuleType]) -> None:
    modules.update(
        (name, module)
        for name, module in sys.modules.items()
        if name.startswith(("zope", "readline"))
    )
    sys.modules.clear()
    sys.modules.update(modules)


class Pytester:
    __test__ = False
    CLOSE_STDIN = b""

    class TimeoutExpired(Exception):  # noqa: N818 - matches pytest public exception
        pass

    def __init__(
        self,
        request: NativeIndependentRequest,
        tmp_path_factory: TempPathFactory,
        monkeypatch: MonkeyPatch,
    ) -> None:
        function_name = getattr(request.function, "__name__", None)
        if isinstance(function_name, str):
            name = function_name
        else:
            from .protocol import Node  # noqa: PLC0415 - lazy collector protocol import

            assert isinstance(request.node, Node)
            name = request.node.name
        self._name = name
        self.path = tmp_path_factory.mktemp(name, numbered=True)
        self._test_tmproot = tmp_path_factory.mktemp(f"tmp-{name}", numbered=True)
        self._request = request
        self._modules = dict(sys.modules)
        self._paths = (sys.path[:], sys.meta_path[:])
        request.addfinalizer(self._finalize)
        self._monkeypatch = monkeypatch
        from .protocol import Config  # noqa: PLC0415 - lazy configuration protocol import

        assert isinstance(request.config, Config)
        self._method = request.config.getoption("--runpytest")
        self.plugins: list[object] = []
        monkeypatch.chdir(self.path)
        monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(self._test_tmproot))
        monkeypatch.delenv("TOX_ENV_DIR", raising=False)
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
        monkeypatch.setenv("HOME", str(self.path))
        monkeypatch.setenv("USERPROFILE", str(self.path))
        monkeypatch.setenv("PY_COLORS", "0")

    def _finalize(self) -> None:
        _restore_modules(self._modules)
        sys.path[:], sys.meta_path[:] = self._paths

    def _parsed_configuration(
        self, args: Sequence[str | os.PathLike[str]]
    ) -> NativeParsedConfiguration:
        from vfy import native  # noqa: PLC0415 - a parsed configuration is created on demand

        configuration = native._pytest.NativeParsedConfiguration(
            str(Path.cwd()), [str(arg) for arg in self._with_basetemp(args)], self.plugins
        )
        self._request.addfinalizer(configuration.close)
        return configuration

    def parseconfig(self, *args: str | os.PathLike[str]) -> Config:
        return self._parsed_configuration(args).config

    def parseconfigure(self, *args: str | os.PathLike[str]) -> Config:
        configuration = self._parsed_configuration(args)
        configuration.configure()
        return configuration.config

    def inline_genitems(self, *args: str | os.PathLike[str]) -> tuple[list[Item], HookRecorder]:
        recorder = self.inline_run("--collect-only", *args)
        return [
            cast("Item", vars(call)["item"]) for call in recorder.getcalls("pytest_itemcollected")
        ], recorder

    def inline_run(
        self,
        *args: str | os.PathLike[str],
        plugins: Iterable[object] = (),
        no_reraise_ctrlc: bool = False,
    ) -> HookRecorder:
        from .entry import main  # noqa: PLC0415 - an inline session starts on demand
        from .unraisable import gc_collect_iterations_key  # noqa: PLC0415 - inline runs only

        importlib.invalidate_caches()
        modules = dict(sys.modules)
        path, meta_path = sys.path[:], sys.meta_path[:]
        recorder = HookRecorder()

        class RecorderPlugin:
            @staticmethod
            def pytest_configure(config: Config) -> None:
                nonlocal recorder
                recorder = HookRecorder(config.pluginmanager)
                config.stash[gc_collect_iterations_key] = 0

        try:
            status = main(
                [os.fspath(arg) for arg in args], plugins=[*plugins, RecorderPlugin()], inline=True
            )
            recorder.ret = _exit_code(status)
            if status == ExitCode.INTERRUPTED and not no_reraise_ctrlc:
                calls = recorder.getcalls("pytest_keyboard_interrupt")
                if calls and getattr(vars(calls[-1])["excinfo"], "type", None) is KeyboardInterrupt:
                    raise KeyboardInterrupt
            return recorder
        finally:
            try:
                recorder.finish_recording()
            finally:
                _restore_modules(modules)
                sys.path[:], sys.meta_path[:] = path, meta_path

    def makefile(self, ext: str, *args: str, **kwargs: str) -> Path:
        if ext and not ext.startswith("."):
            raise ValueError(
                f"pytester.makefile expects a file extension, try .{ext} instead of {ext}"
            )
        items = list(kwargs.items())
        if args:
            items.insert(0, (self._name, "\n".join(map(str, args))))
        result = None
        for name, source in items:
            path = self.path.joinpath(name).with_suffix(ext)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(source).strip(), encoding="utf8")
            if result is None:
                result = path
        assert result is not None
        return result

    def makepyfile(self, *args: str, **kwargs: str) -> Path:
        return self.makefile(".py", *args, **kwargs)

    def makeconftest(self, source: str) -> Path:
        return self.makepyfile(conftest=source)

    def makeini(self, source: str) -> Path:
        return self.makefile(".ini", tox=source)

    def makepyprojecttoml(self, source: str) -> Path:
        return self.makefile(".toml", pyproject=source)

    def maketxtfile(self, *args: str, **kwargs: str) -> Path:
        return self.makefile(".txt", *args, **kwargs)

    def mkdir(self, name: str | os.PathLike[str]) -> Path:
        path = self.path / name
        path.mkdir()
        return path

    def syspathinsert(self, path: str | os.PathLike[str] | None = None) -> None:
        self._monkeypatch.syspath_prepend(str(self.path if path is None else path))

    def _with_basetemp(
        self, args: Sequence[str | os.PathLike[str]]
    ) -> Sequence[str | os.PathLike[str]]:
        if any(str(arg).startswith("--basetemp") for arg in args):
            return args
        return (*args, f"--basetemp={self.path.parent / 'basetemp'}")

    def runpytest(self, *args: str | os.PathLike[str], timeout: float | None = None) -> RunResult:
        args = self._with_basetemp(args)
        if self._method == "inprocess":
            if timeout is not None:
                raise TypeError("timeout is only supported for subprocess runs")
            return self.runpytest_inprocess(*args)
        return self.runpytest_subprocess(*args, timeout=timeout)

    def runpytest_inprocess(
        self,
        *args: str | os.PathLike[str],
        syspathinsert: bool = False,
        plugins: Iterable[object] = (),
        no_reraise_ctrlc: bool = False,
    ) -> RunResult:
        from .stdio import SysCaptureIO  # noqa: PLC0415 - inline stream capture is on demand

        if syspathinsert:
            self.syspathinsert()
        start = time.monotonic()
        capture = SysCaptureIO()
        capture.resume()
        try:
            try:
                recorder = self.inline_run(
                    *args, plugins=plugins, no_reraise_ctrlc=no_reraise_ctrlc
                )
            except SystemExit as error:
                recorder = HookRecorder()
                code = error.code
                recorder.ret = 0 if code is None else code if isinstance(code, int) else 1
            except Exception:  # noqa: BLE001 - pytester reports unexpected inline runner errors
                traceback.print_exc()
                recorder = HookRecorder()
                recorder.ret = ExitCode.INTERNAL_ERROR
        finally:
            try:
                out, err = capture.readouterr()
                capture.write_original(out, err)
            finally:
                capture.close()
        assert recorder.ret is not None
        result = RunResult(
            recorder.ret, out.splitlines(), err.splitlines(), time.monotonic() - start
        )
        result.reprec = recorder
        return result

    def runpytest_subprocess(
        self, *args: str | os.PathLike[str], timeout: float | None = None
    ) -> RunResult:
        index = 0
        while True:
            root = self.path / f"runpytest-{index}"
            try:
                root.mkdir(mode=0o700)
                break
            except FileExistsError:
                index += 1
        command = [sys.executable, "-mpytest"]
        for plugin in reversed(self.plugins):
            if not isinstance(plugin, str):
                raise ValueError(
                    "Specifying plugins as objects is not supported in pytester subprocess mode; "
                    f"specify by name instead: {plugin}"
                )
            command.extend(("-p", plugin))
        command.extend((f"--basetemp={root}", *(os.fspath(arg) for arg in args)))
        return self.run(*command, timeout=timeout)

    def run(
        self,
        *cmdargs: str | os.PathLike[str],
        timeout: float | None = None,
        stdin: bytes | IO[bytes] | IO[str] | int | None = CLOSE_STDIN,
    ) -> RunResult:
        command = tuple(os.fspath(argument) for argument in cmdargs)
        environment = os.environ.copy()
        environment["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(Path.cwd()), environment.get("PYTHONPATH", "")))
        )
        print("running:", *command)  # noqa: T201 - pytester echoes the child command
        print("     in:", Path.cwd())  # noqa: T201 - pytester echoes the child directory
        started = time.monotonic()
        stdout_path = self.path / "stdout"
        stderr_path = self.path / "stderr"
        with (
            stdout_path.open("w", encoding="utf8") as stdout,
            stderr_path.open("w", encoding="utf8") as stderr,
        ):
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE if isinstance(stdin, bytes) else stdin,
                stdout=stdout,
                stderr=stderr,
                env=environment,
            )
            try:
                process.communicate(
                    input=stdin if isinstance(stdin, bytes) else None, timeout=timeout
                )
            except subprocess.TimeoutExpired as error:
                process.kill()
                process.wait()
                raise self.TimeoutExpired(
                    f"{timeout} second timeout expired running: {command}"
                ) from error
            ret = process.returncode
        duration = time.monotonic() - started
        out = stdout_path.read_text(encoding="utf8").splitlines()
        err = stderr_path.read_text(encoding="utf8").splitlines()
        for line in out:
            print(line)  # noqa: T201 - pytester replays the child output
        for line in err:
            print(line, file=sys.stderr)  # noqa: T201 - pytester replays the child error stream
        return RunResult(ret, out, err, duration)


class Testdir:
    __test__ = False
    TimeoutExpired = Pytester.TimeoutExpired
    CLOSE_STDIN = Pytester.CLOSE_STDIN

    def __init__(self, pytester: Pytester) -> None:
        self._pytester = pytester

    @property
    def tmpdir(self) -> LegacyPath:
        return LegacyPath(self._pytester.path)

    def makepyfile(self, *args: str, **kwargs: str) -> LegacyPath:
        return LegacyPath(self._pytester.makepyfile(*args, **kwargs))

    def makefile(self, ext: str, *args: str, **kwargs: str) -> LegacyPath:
        return LegacyPath(self._pytester.makefile(ext, *args, **kwargs))

    def makeconftest(self, source: str) -> LegacyPath:
        return LegacyPath(self._pytester.makeconftest(source))

    def makeini(self, source: str) -> LegacyPath:
        return LegacyPath(self._pytester.makeini(source))

    def makepyprojecttoml(self, source: str) -> LegacyPath:
        return LegacyPath(self._pytester.makepyprojecttoml(source))

    def maketxtfile(self, *args: str, **kwargs: str) -> LegacyPath:
        return LegacyPath(self._pytester.maketxtfile(*args, **kwargs))

    def mkdir(self, name: str | os.PathLike[str]) -> LegacyPath:
        return LegacyPath(self._pytester.mkdir(name))

    def run(
        self,
        *cmdargs: str | os.PathLike[str],
        timeout: float | None = None,
        stdin: bytes | IO[bytes] | IO[str] | int | None = CLOSE_STDIN,
    ) -> RunResult:
        return self._pytester.run(*cmdargs, timeout=timeout, stdin=stdin)

    def syspathinsert(self, path: str | os.PathLike[str] | None = None) -> None:
        self._pytester.syspathinsert(path)

    def parseconfig(self, *args: str | os.PathLike[str]) -> Config:
        return self._pytester.parseconfig(*args)

    def parseconfigure(self, *args: str | os.PathLike[str]) -> Config:
        return self._pytester.parseconfigure(*args)

    def inline_genitems(self, *args: str | os.PathLike[str]) -> tuple[list[Item], HookRecorder]:
        return self._pytester.inline_genitems(*args)

    def inline_run(
        self,
        *args: str | os.PathLike[str],
        plugins: Iterable[object] = (),
        no_reraise_ctrlc: bool = False,
    ) -> HookRecorder:
        return self._pytester.inline_run(*args, plugins=plugins, no_reraise_ctrlc=no_reraise_ctrlc)

    def runpytest(self, *args: str | os.PathLike[str], timeout: float | None = None) -> RunResult:
        return self._pytester.runpytest(*args, timeout=timeout)

    def runpytest_subprocess(
        self, *args: str | os.PathLike[str], timeout: float | None = None
    ) -> RunResult:
        return self._pytester.runpytest_subprocess(*args, timeout=timeout)

    def runpytest_inprocess(
        self,
        *args: str | os.PathLike[str],
        syspathinsert: bool = False,
        plugins: Iterable[object] = (),
        no_reraise_ctrlc: bool = False,
    ) -> RunResult:
        return self._pytester.runpytest_inprocess(
            *args, syspathinsert=syspathinsert, plugins=plugins, no_reraise_ctrlc=no_reraise_ctrlc
        )


@fixture
def pytester(
    request: NativeIndependentRequest, tmp_path_factory: TempPathFactory, monkeypatch: MonkeyPatch
) -> Pytester:
    return Pytester(request, tmp_path_factory, monkeypatch)


@fixture
def testdir(pytester: Pytester) -> Testdir:
    return Testdir(pytester)
