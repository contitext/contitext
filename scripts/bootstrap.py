#!/usr/bin/env python3
"""Install a self-hosted Core from this checkout without installing Python packages.

Equivalent to `contitext server install --directory <checkout>`: writes a
private .env, a private agent credential and connection profile, then starts
the deployment with Docker Compose. Run with --help for options.
"""
import argparse
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from contitext.server_setup import SetupError, add_arguments, install  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bootstrap.py", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command")
    add_arguments(commands)
    args = parser.parse_args(["server", "install", "--directory", str(root), *(sys.argv[1:] if argv is None else argv)])
    try:
        print(json.dumps(install(args), indent=2))
    except SetupError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
