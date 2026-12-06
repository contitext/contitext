"""Short, offline task directory; no implicit installation or network calls."""
def document():
    return {'ok': True, 'tasks': [
        {'task': 'Install a client', 'command': 'brew install jessysw/tap/contitext',
         'alternative': 'uv tool install contitext'},
        {'task': 'Upgrade this client', 'command': 'contitext upgrade',
         'note': 'Current-series patches. Use latest or VERSION for an explicit series change.'},
        {'task': 'Install a server', 'command': 'contitext server install --help'},
        {'task': 'Upgrade a server', 'command': 'contitext server upgrade --help'},
        {'task': 'Add a connection', 'command': 'contitext connection add --help'},
        {'task': 'Install or refresh agent connections',
         'command': 'contitext agents install --target codex --target claude'},
    ], 'notes': [
        'Run client commands on the client machine; server commands on the Docker server.',
        'Reload MCP in the agent after installation. Saved conversation routes remain unchanged.',
        'Contitext uses MCP. ACP connects an editor to an agent; it is not a separate Contitext installation.',
        'The npm launcher is retired. Use Homebrew or Python tooling.',
    ], 'documentation': 'https://github.com/contitext/contitext/blob/main/docs/setup.md'}
