"""Parse `vfy test` arguments with the Rust parser and report errors."""

from __future__ import annotations

import argparse
import re
import sys
from typing import TYPE_CHECKING, NoReturn

from vfy._cli_arguments import escape_arguments, is_test_command, restore_record
from vfy.command_config import prepare_command
from vfy.errors import PytestConfigurationError, VfyError
from vfy.native import parse_test_cli

if TYPE_CHECKING:
    from collections.abc import Sequence


def _render_arguments(argv: Sequence[str]) -> list[str]:
    """Preserve the parser's bare global color handling when rendering errors."""
    raw = list(argv)
    for index in range(len(raw) - 1):
        if (
            raw[index : index + 2] == ["--color", "test"]
            and not is_test_command(raw[: index + 1])
            and is_test_command(raw[: index + 2])
        ):
            raw[index] = "--color=always"
            break
    return raw


def _native_arguments(argv: Sequence[str]) -> dict[str, object]:
    try:
        return parse_test_cli(list(argv))
    except UnicodeEncodeError:
        escaped, marker = escape_arguments(argv)
        return restore_record(parse_test_cli(escaped), marker)


def _render_help(argv: Sequence[str]) -> None:
    from vfy.cli_parser import _build_test_parser  # noqa: PLC0415 - only help needs the parser

    _build_test_parser().parse_known_args(_render_arguments(argv))


def _reject_arguments(argv: Sequence[str], error: ValueError) -> NoReturn:
    from vfy.cli_parser import (  # noqa: PLC0415 - only usage diagnostics need the parser
        _add_test_options,
        _build_test_parser,
    )

    parser = _build_test_parser()
    parsed, _ = parser.parse_known_args(_render_arguments(argv))
    if parsed.pytest_args:
        tail_parser = argparse.ArgumentParser(prog="vfy test", add_help=False, allow_abbrev=False)
        _add_test_options(tail_parser)
        tail_parser.parse_known_args(parsed.pytest_args)
    parser.error(str(error))


def parse(argv: Sequence[str]) -> argparse.Namespace:
    if "--" in argv:
        raise VfyError("vfy test accepts pytest options directly; remove the `--` separator")
    if "--help" in argv or "-h" in argv:
        _render_help(argv)
    try:
        values = _native_arguments(argv)
    except ValueError as error:
        _reject_arguments(argv, error)
    return argparse.Namespace(**values)


def main(argv: Sequence[str]) -> int:
    try:
        args, _, config = prepare_command(parse(argv))
        from .command import run_test  # noqa: PLC0415 - help and errors stop at parsing

        return run_test(args, config)
    except PytestConfigurationError as exc:
        print(f"ERROR: {exc}\n", file=sys.stderr)  # noqa: T201 - CLI diagnostic
        return 4
    except BrokenPipeError:
        raise  # vfy.entry ends the process quietly.
    except (VfyError, OSError, re.error, ValueError) as exc:
        print(f"vfy: error: {exc}", file=sys.stderr)  # noqa: T201 - CLI diagnostic
        return 1
