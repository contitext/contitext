"""Exercise independent client configuration, authentication and recovery guidance."""
import argparse

import pytest

from contitext.diagnostics import client_config


def test_stdio_client_config_overlays_private_files():
    options = argparse.Namespace(config_file="/private/server.env", executable="/venv/bin/contitext", credential_file="/private/Agent B's token.env")
    value = client_config(options)["mcpServers"]["contitext"]
    assert value["command"] == "/venv/bin/contitext"
    assert value["args"] == ["--env-file", options.config_file, "--env-file", options.credential_file, "mcp"]
    assert "env" not in value
    options.credential_file = "relative.env"
    with pytest.raises(ValueError, match="absolute"):
        client_config(options)
    with pytest.raises(ValueError, match="absolute --config-file"):
        client_config(argparse.Namespace(config_file="relative.env"))
