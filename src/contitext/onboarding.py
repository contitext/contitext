"""Generate private configuration without installing or contacting services."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--workspace", default="personal", help="Initial workspace slug; does not select a conversation project.")
    parser.add_argument("--workspace-name", default=None, help="Workspace display name.")
    parser.add_argument("--project", default="welcome", help="Initial project identifier; never a conversation default.")
    parser.add_argument("--name", default=None, help="Project display name.")
    parser.add_argument("--principal-name", default="Local owner", help="Display name of the first human user.")
    parser.add_argument("--output", type=Path, default=Path(".env"))


def initialize(args) -> dict:
    """Write a new private configuration in the 0.13 deployment shape.

    With DATABASE_URL in the environment (a native installation using an
    existing database) that URL is written as the service database URL.
    """
    from contitext.server_setup import SetupError, configuration, write_configuration
    try:
        values, summary, token = configuration(workspace=args.workspace, workspace_name=args.workspace_name,
                                               project=args.project, project_name=args.name,
                                               user=args.principal_name, http=False)
        values["CONTITEXT_MCP_TOKEN"] = token
    except SetupError as exc:
        raise ValueError(str(exc)) from None
    native = os.environ.get("DATABASE_URL")
    if native:
        if not native.startswith(("postgresql+psycopg://", "postgresql://")) or any(c in native for c in "\r\n\\'"):
            raise ValueError("DATABASE_URL must be a single-line PostgreSQL URL with URL-encoded credentials")
        values["DATABASE_URL"] = native
    write_configuration(args.output, values)
    return {"configuration": str(args.output.resolve()), "workspace": args.workspace,
            "project_id": args.project, "project_reference": summary["project_reference"],
            "principal_id": summary["principal_id"]}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        result = initialize(args)
    except FileExistsError:
        parser.error("configuration already exists; preserved without changes")
    except (ValueError, OSError):
        parser.error("cannot create configuration; check arguments, directory permissions, and DATABASE_URL")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
