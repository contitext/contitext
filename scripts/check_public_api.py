#!/usr/bin/env python3
"""Check installed public REST routes and their unauthenticated boundary."""
import argparse
import json
from urllib.error import HTTPError
from urllib.request import Request,urlopen

# Explicit public user surfaces; trusted operator methods must never become
# endpoints. Keep the method allowlist strict when adding a reviewed interface.
WORKSPACE_ROUTES={
    '/v1/audit/workspaces/{workspace}':{'get'},
    '/v1/management/workspaces/lifecycle':{'get'},
    '/v1/management/workspaces/{workspace}/lifecycle':{'get'},
    '/v1/management/workspaces/{workspace}/delete':{'post'},
    '/v1/management/workspaces/{workspace}/restore':{'post'},
    '/v1/management/workspaces/{workspace}/purge':{'post'},
    '/v1/management/workspaces/{workspace}/members':{'get','put'},
    '/v1/management/workspaces/{workspace}/self':{'get'},
    '/v1/management/workspaces/{workspace}/people':{'get'},
    '/v1/management/workspaces/{workspace}/leave':{'post'},
}


def check(base_url):
    with urlopen(base_url+'/openapi.json',timeout=10) as response:
        schema=json.load(response)
    paths=schema['paths']
    assert not any(word in path for path in paths for word in ('/admin','/credentials','/principals'))
    actual={path:set(methods) for path,methods in paths.items() if '/workspaces' in path}
    assert actual==WORKSPACE_ROUTES, 'unexpected workspace administration route or method'
    for path,methods in WORKSPACE_ROUTES.items():
        target=path.replace('{workspace}','synthetic-unknown-workspace')
        for method in methods:
            request=Request(base_url+target,method=method.upper(),data=b'{}' if method!='get' else None,
                            headers={'Content-Type':'application/json'})
            try:
                with urlopen(request,timeout=10):raise AssertionError('unauthenticated workspace operation succeeded')
            except HTTPError as error:
                assert error.code==401, 'workspace route must require authentication'
    print('Public REST workspace routes and authentication boundary passed')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base_url')
    check(parser.parse_args().base_url.rstrip('/'))
