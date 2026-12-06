"""Reuse only a trusted, successful full matrix for the exact release commit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request


def trusted(run, repository, sha):
    return (run.get('head_sha')==sha and run.get('conclusion')=='success' and run.get('status')=='completed'
        and run.get('event') in {'push','schedule','workflow_dispatch'} and run.get('head_branch')=='main'
        and run.get('path')=='.github/workflows/ci.yml'
        and (run.get('head_repository') or {}).get('full_name')==repository)


def api(path):
    request=urllib.request.Request('https://api.github.com'+path,headers={
        'Authorization':'Bearer '+os.environ['GH_TOKEN'],'Accept':'application/vnd.github+json',
        'X-GitHub-Api-Version':'2022-11-28','User-Agent':'contitext-release-gate'})
    with urllib.request.urlopen(request,timeout=30) as response:return json.load(response)


def find(repository,sha):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository) or not re.fullmatch('[0-9a-f]{40}',sha):
        raise ValueError('invalid release repository or commit')
    runs=api(f'/repos/{repository}/actions/workflows/ci.yml/runs?'+urllib.parse.urlencode({'head_sha':sha,'branch':'main','status':'success','per_page':100}))
    workflow=api(f'/repos/{repository}/actions/workflows/ci.yml')
    for run in runs['workflow_runs']:
        if trusted(run,repository,sha) and run.get('workflow_id')==workflow['id']:
            artifacts=api(f'/repos/{repository}/actions/runs/{run["id"]}/artifacts?per_page=100')['artifacts']
            names={a['name'] for a in artifacts if not a['expired']}
            if {'full-matrix-gate','distributions','oci-candidate'}<=names:return run
    raise ValueError('No successful trusted full-matrix CI with retained artifacts for this exact commit. Run CI on main before publishing.')


def digest(path):
    value=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):value.update(chunk)
    return value.hexdigest()


def manifest(root,sha,run,attempt):
    paths=sorted(p for directory in ('dist','candidate') for p in (root/directory).rglob('*') if p.is_file())
    if not list((root/'dist').glob('*.whl')) or not (root/'candidate/candidate.oci.tar').is_file():
        raise ValueError('verified distribution and OCI artifacts are required')
    candidate=json.loads((root/'candidate/candidate.json').read_text())
    if candidate['revision']!=sha:raise ValueError('OCI candidate belongs to a different commit')
    for arch in ('amd64','arm64'):
        if json.loads((root/f'candidate/smoke-{arch}.json').read_text()).get('ok') is not True:raise ValueError('OCI verification did not pass')
    return {'format':1,'full_matrix':True,'commit':sha,'run_id':int(run),'run_attempt':int(attempt),
        'files':{str(p.relative_to(root)):digest(p) for p in paths}}


def verify(root,value,sha,run,attempt):
    if value.get('format')!=1 or value.get('full_matrix') is not True or value.get('commit')!=sha or value.get('run_id')!=int(run) or value.get('run_attempt')!=int(attempt):
        raise ValueError('release gate is not the successful full matrix for the exact commit and attempt')
    actual={str(p.relative_to(root)) for d in ('dist','candidate') for p in (root/d).rglob('*') if p.is_file()}
    if actual!=set(value['files']):raise ValueError('release artifact inventory differs from the gate')
    for relative,expected in value['files'].items():
        path=Path(relative)
        if path.is_absolute() or '..' in path.parts or path.parts[0] not in ('dist','candidate'):
            raise ValueError('unsafe gate path')
        if digest(root/path)!=expected:raise ValueError('release artifact checksum differs from the gate')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['find','write','verify']);parser.add_argument('--root',type=Path,default=Path('.'));parser.add_argument('--run');parser.add_argument('--attempt');args=parser.parse_args()
    sha=os.environ['GITHUB_SHA']
    if args.action=='find':
        run=find(os.environ['GITHUB_REPOSITORY'],sha)
        with open(os.environ['GITHUB_OUTPUT'],'a') as out:out.write(f'run_id={run["id"]}\nattempt={run["run_attempt"]}\n')
    elif args.action=='write':
        value=manifest(args.root,sha,os.environ['GITHUB_RUN_ID'],os.environ['GITHUB_RUN_ATTEMPT'])
        (args.root/'release-gate.json').write_text(json.dumps(value,sort_keys=True,indent=2)+'\n')
    else:verify(args.root,json.loads((args.root/'release-gate.json').read_text()),sha,args.run,args.attempt)


if __name__=='__main__':
    try:main()
    except (ValueError,KeyError) as error:raise SystemExit(str(error))
