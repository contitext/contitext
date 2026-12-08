#!/usr/bin/env python3
"""Check that a deployed server's management routes refuse unauthenticated calls.

The reviewed route list itself is compared with the REST contract snapshot by
tests/test_integration_contract.py; a deployed server does not publish its schema.
"""
import argparse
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
    for path,methods in WORKSPACE_ROUTES.items():
        target=path.replace('{workspace}','synthetic-unknown-workspace')
        for method in methods:
            request=Request(base_url+target,method=method.upper(),data=b'{}' if method!='get' else None,
                            headers={'Content-Type':'application/json'})
            try:
                with urlopen(request,timeout=10):raise AssertionError('unauthenticated workspace operation succeeded')
            except HTTPError as error:
                assert error.code==401, 'workspace route must require authentication'
    for path in ('/openapi.json','/docs','/v1/admin','/v1/credentials','/v1/principals'):
        try:
            with urlopen(base_url+path,timeout=10):raise AssertionError(f'{path} must not be served')
        except HTTPError as error:
            assert error.code in (401,404), f'{path} answered {error.code}'
    print('Management routes refuse unauthenticated calls; no schema or operator routes are served')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base_url')
    check(parser.parse_args().base_url.rstrip('/'))
