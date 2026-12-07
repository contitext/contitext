"""A self-run stdio Contitext server for tests: a private dotenv plus its seed.

Replaces the removed ``contitext init`` and ``contitext admin seed`` steps.
The returned file is used as ``contitext --env-file FILE mcp``.
"""
from __future__ import annotations

import os
from pathlib import Path


def stdio_server(path: Path, *, project: str = "demo", workspace: str = "personal",
                 name: str | None = None, user: str = "Local owner", seed: bool = True) -> dict:
    """Write a 0600 dotenv for a stdio server on ``DATABASE_URL`` and seed it once."""
    from contitext.admin import SeedDocument, seed_database
    from contitext.server_setup import configuration, write_configuration
    values, summary, token = configuration(workspace=workspace, project=project, project_name=name,
                                           user=user, http=False)
    values["CONTITEXT_MCP_TOKEN"] = token
    database_url = os.environ["DATABASE_URL"]
    values["DATABASE_URL"] = database_url
    write_configuration(path, values)
    if seed:
        document = SeedDocument.model_validate_json(values["CONTITEXT_SEED_JSON"])
        if not seed_database(database_url, document, if_empty=True)["principals"]:
            raise RuntimeError("the database already has data; use a new database for a stdio test server")
    return {"configuration": str(path.resolve()), "workspace": workspace, "project_id": project,
            "project_reference": summary["project_reference"], "principal_id": summary["principal_id"],
            "token": token}



if __name__ == "__main__":
    # CI: prepare a stdio server for an installed wheel; prints no token.
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("--project", default="demo")
    options = parser.parse_args()
    result = stdio_server(options.output, project=options.project)
    result.pop("token")
    print(json.dumps(result, sort_keys=True))
