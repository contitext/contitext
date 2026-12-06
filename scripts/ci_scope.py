"""Classify changed paths; packaged instructions are code, not documentation-only."""
import argparse
import json
import subprocess
from pathlib import Path

PACKAGED_MARKDOWN = {'integrations/PROJECT-CONTEXT-PROTOCOL.md'}
HEAVY_NAMES = {'pyproject.toml','MANIFEST.in','build_backend.py','server.json','compose.yaml','compose.yml','.dockerignore','tests/python314-compatibility.txt','src/contitext/server_ops.py','src/contitext/agents_cli.py','src/contitext/install_agent_adapters.py'}


def scope(paths, *, event):
    docs = bool(paths) and all((p.startswith('docs/') or p.endswith('.md')) and p not in PACKAGED_MARKDOWN and not p.startswith('src/') for p in paths)
    full = event in {'schedule','workflow_dispatch'} or event == 'push' and not docs
    heavy = full or any(p in HEAVY_NAMES or p.startswith(('Dockerfile','.github/workflows/','src/contitext/migrations/','npm/','scripts/')) or p.endswith(('requirements.txt','constraints.txt')) for p in paths)
    matrix = {'include': ([{'python':p,'dependencies':'latest','postgres':g} for p in ('3.11','3.12','3.13','3.14') for g in ('16','18')]
        + [{'python':'3.14','dependencies':'compatibility-floor','postgres':'16'}]) if full else [{'python':'3.13','dependencies':'latest','postgres':'18'}]}
    return {'docs_only':str(docs and not full).lower(),'full':str(full).lower(),'heavy':str(heavy and not docs or full).lower(), 'matrix':json.dumps(matrix,separators=(',',':'))}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--base');parser.add_argument('--event',required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.event in {'schedule','workflow_dispatch'}:
        paths=[]
    else:
        paths=subprocess.check_output(['git','diff','--name-only','-z',args.base,'HEAD'],text=True).rstrip('\0').split('\0')
    values=scope(paths,event=args.event)
    with args.output.open('a') as stream:
        for key,value in values.items():stream.write(f'{key}={value}\n')
    Path('changed-paths.json').write_text(json.dumps(paths))


if __name__=='__main__':main()
