"""Actual model-mediated chat command checks, separate from transport assertions."""
import asyncio
import json
import os
from pathlib import Path
import shlex

import pytest

from contitext.connections import client_config, entry_for
from contitext.routes import current
from native_claude_harness import NativeClaude, ClaudeReport
from test_routes import pair

pytestmark = pytest.mark.skipif(os.environ.get('CONTITEXT_NATIVE_CLAUDE') != '1',
                                reason='explicit native Claude chat acceptance only')


def test_native_claude_understands_installed_commands(pair, tmp_path):
    registry, _, _ = pair
    config = client_config(registry)
    helper = [next(iter(config['mcpServers'].values()))['command'], '-I', '-m', 'contitext.cli','--json',
              '--connections-file', str(registry)]
    protocol = (Path(__file__).parents[1]/'integrations/PROJECT-CONTEXT-PROTOCOL.md').read_text()
    routing = {'route_helper': helper, 'connections': [
        {'name': name, 'server': 'contitext-'+name, **entry_for(registry, name)[2]['_contitext']}
        for name in ('private', 'hosted')]}
    protocol += '\nTrusted installed named connection configuration:\n'+json.dumps(routing)
    report = ClaudeReport()

    async def scenario():
        async with NativeClaude(tmp_path/'claude-chat', config, protocol=protocol,
                                helper=shlex.join(helper)) as client:
            thread = await client.start()
            scope = 'claude:'+thread
            text, calls, errors = await client.chat(thread, 'contitext: us team/website')
            assert 'Unknown Contitext command.' in text and 'Contitext chat commands:' in text
            assert not calls and not errors and current(registry, scope)['route'] is None
            report.passed('native Claude typo returns canonical help without tools or state changes')
            text, calls, errors = await client.chat(thread, 'contitext: status')
            assert not errors and current(registry, scope)['route'] is None, calls
            assert calls and all(call['name'] == 'Bash' for call in calls)
            assert all('route current' in call['input']['command'] for call in calls)
            report.passed('native Claude unbound status reads the helper without guessing a project')
            text, calls, errors = await client.chat(thread, 'contitext: use --connection private team/website')
            assert not errors
            route = current(registry, scope)['route']
            assert route['binding']['project_id'] == 'team/website'
            assert route['identity'] == entry_for(registry, 'private')[2]['_contitext']
            assert any(call['name'] == 'Bash' and 'route select' in call['input']['command'] for call in calls)
            assert not any(call['name'].endswith('__project_bind') for call in calls)
            report.passed('native Claude explicit use selects the real private route through the installed helper')
            text, calls, errors = await client.chat(thread, 'contitext: status')
            assert not errors and current(registry, scope)['route'] == route
            assert any(call['name'] == 'mcp__contitext-private__project_current' for call in calls)
            assert any(call['name'] == 'mcp__contitext-private__context_get' and
                       call['input']['route_scope_id'] == scope for call in calls)
            assert not any(call['name'].startswith('mcp__contitext-hosted__') for call in calls)
            report.passed('native Claude bound status uses only the selected account and verified scope')
    asyncio.run(scenario())
