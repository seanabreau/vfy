"""Command-line interface for vfy."""

from __future__ import annotations

import os
import re
import sys
from typing import TYPE_CHECKING

from .cli_parser import _parse_args, build_parser
from .errors import PytestConfigurationError, VfyError
from .native import clean_cache
from .output import OutputPolicy

if TYPE_CHECKING:
    import argparse

    from .config_types import Config, ReportConfig

__all__ = ["build_parser", "main"]


def _cache_command(args: argparse.Namespace) -> int:
    from pathlib import Path  # noqa: PLC0415 - cache paths are used only here

    cache_dir = Path.cwd() / ".vfy"
    if args.cache_command == "dir":
        print(cache_dir)
        return 0
    from .cli_output import _message  # noqa: PLC0415 - cache confirmation

    if clean_cache(cache_dir):
        _message(args, f"Removed vfy cache: {cache_dir}")
    else:
        _message(args, f"Cache directory does not exist: {cache_dir}")
    return 0


def _prepare_command(argv: list[str] | None) -> tuple[argparse.Namespace, ReportConfig, Config]:
    args = _parse_args(argv)
    from .command_config import prepare_command  # noqa: PLC0415 - help and version stop at parsing

    return prepare_command(args)


def _main(argv: list[str] | None = None) -> int:
    args, report_config, config = _prepare_command(argv)
    if args.command == "test":
        from .run.command import run_test  # noqa: PLC0415 - test command only

        return run_test(args, config)
    output = OutputPolicy.from_args(args)
    output.diagnostic(
        f"Configuration: {args.config_source or 'defaults'} ({args.config_discovery})"
    )
    for name in ("mode", "workers", "history", "timeout", "data_file"):
        if hasattr(args, name):
            output.diagnostic(f"{name}: {getattr(args, name)}")
    if args.command == "explain":
        from .cli_explain import _explain  # noqa: PLC0415 - explain command only

        return _explain(args, config)
    if args.command == "mutate":
        from .mutate import run_mutation  # noqa: PLC0415 - mutation is an optional workflow

        if args.max_mutations < 0:
            raise VfyError(f"--max-mutations must be 0 or greater, not {args.max_mutations}")
        return run_mutation(args, config)
    if args.command == "config":
        from .command_config import config_command  # noqa: PLC0415 - config command only

        return config_command(args, config)
    if args.command == "diagnostics":
        from . import cli_diagnostics  # noqa: PLC0415 - diagnostics command only

        return cli_diagnostics._diagnostics_command(args, config)
    if args.command == "cache":
        return _cache_command(args)

    from .cli_coverage import _coverage_command  # noqa: PLC0415 - coverage commands only

    return _coverage_command(args, report_config, config)


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        os.environ["VFY_IN_PROCESS_PYTEST"] = "1"
    try:
        return _main(argv)
    except PytestConfigurationError as exc:
        print(f"ERROR: {exc}\n", file=sys.stderr)
        return 4
    except BrokenPipeError:
        raise  # vfy.entry ends the process quietly.
    except (VfyError, OSError, re.error, ValueError) as exc:
        print(f"vfy: error: {exc}", file=sys.stderr)
        return 1
