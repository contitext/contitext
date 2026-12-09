"""The `contitext` command."""
from __future__ import annotations

import argparse
import json
import sys

from contitext import __version__


def _emit(as_json: bool):
    def emit(value) -> int:
        if as_json or not isinstance(value, (dict, list)):
            print(json.dumps(value, indent=None if as_json else 2, ensure_ascii=False, default=str))
        else:
            print(json.dumps(value, indent=2, ensure_ascii=False, default=str))
        return 0
    return emit


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="contitext", description="Shared project context for AI agents.")
    root.add_argument("--version", action="version", version=f"contitext {__version__}")
    root.add_argument("--json", action="store_true", help="Machine-readable output.")
    commands = root.add_subparsers(dest="command", metavar="COMMAND")
    from contitext import server_cli
    server_cli.add_parser(commands)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if not args.command:
        parser().print_help()
        return 0
    emit = _emit(args.json)
    if args.command == "server":
        from contitext import server_cli
        return server_cli.run(args, emit)
    return 2


if __name__ == "__main__":
    sys.exit(main())
