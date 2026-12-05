"""Reviewable stable integration snapshots; no database or network calls."""
import argparse
import asyncio
import json
from pathlib import Path
from uuid import UUID

ROOT=Path(__file__).resolve().parents[1]


def documents():
    from contitext.api import create_app
    from contitext.auth import PrincipalIdentity, TokenStore
    from contitext.mcp_server import create_mcp_server
    from contitext.repository import Repository
    from contitext.service import ContextService
    from contitext.chat_commands import COMMANDS
    identity=PrincipalIdentity(UUID(int=1),'Contract snapshot')
    service=ContextService(Repository(lambda:None))
    server=create_mcp_server(service,identity)
    tools=asyncio.run(server.list_tools())
    mcp=[{'name':tool.name,'inputSchema':tool.inputSchema,'outputSchema':tool.outputSchema} for tool in sorted(tools,key=lambda t:t.name)]
    store=TokenStore.from_json(json.dumps({'snapshot':{'principal_id':str(identity.principal_id),'name':identity.name}}))
    schema=create_app(service=service,token_store=store).openapi()
    schema['info'].pop('version',None)
    # The entire OpenAPI is snapshotted for review. Management/import changes
    # remain preview, so snapshot changes do not themselves promise stability.
    grammar={'commands':list(COMMANDS),'fixtures':json.loads((ROOT/'tests/fixtures/chat-commands.json').read_text())}
    return {'mcp-tools.json':mcp,'rest-openapi.json':schema,'chat-grammar.json':grammar}


def verify(directory, values):
    for name, value in values.items():
        encoded=json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n'
        path=directory/name
        if not path.exists() or path.read_text()!=encoded:
            raise ValueError(f'Contract snapshot changed: {name}. Review compatibility and update the snapshot and CHANGELOG together.')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--write',action='store_true');args=parser.parse_args()
    directory=ROOT/'tests/contracts';directory.mkdir(exist_ok=True)
    values=documents()
    if args.write:
        for name,value in values.items():
            (directory/name).write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n')
    else:
        try:verify(directory,values)
        except ValueError as error:raise SystemExit(str(error))


if __name__=='__main__':main()
