"""Authenticated, bounded management identity discovery without MCP admission."""
from urllib.parse import urlsplit
import httpx
from contitext.resolution import ResolutionError
from contitext.session_client import http_token
from contitext.urls import secure_url


async def inspect_management(profile, timeout=5):
    from contitext.connections import _uuid
    url = urlsplit(secure_url(profile.get('url', '')))
    if url.path != '/mcp' or url.query or url.fragment:
        raise ResolutionError('management identity requires an HTTPS /mcp profile')
    headers = {'Authorization': 'Bearer ' + http_token(profile)}
    pins = profile.get('_contitext')
    if pins:
        headers.update({'x-contitext-instance': pins['instance_id'], 'x-contitext-principal': pins['principal_id']})
    from contitext.tunnel import TunnelError, aendpoint, base_url
    try:
        async with aendpoint(profile) as (endpoint, routing):
            headers.update(routing)
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
                async with client.stream('GET', base_url(endpoint)+'/v1/management/identity', headers=headers) as response:
                    if response.status_code != 200:
                        raise ValueError
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=4096):
                        data.extend(chunk)
                        if len(data) > 16384:
                            raise ValueError
                    import json
                    value = json.loads(data)
                    if not isinstance(value, dict) or value.get('verified') is not True or type(value.get('connection_protocol')) is not int or value['connection_protocol'] != 1:
                        raise ValueError
                    result = {key: _uuid(value.get(key)) for key in ('instance_id', 'principal_id')}
                    if value.get('purpose') not in ('context', 'human_management'):
                        raise ValueError
                    for key in result:
                        if response.headers.get('x-contitext-'+key.removesuffix('_id')) != result[key] or (pins and pins[key] != result[key]):
                            raise ValueError
                    extra = {}
                    if isinstance(value.get('name'), str):
                        extra['name'] = value['name'][:256]
                    if isinstance(value.get('workspaces'), list):
                        extra['workspaces'] = [w for w in value['workspaces'][:100] if isinstance(w, dict)
                                               and isinstance(w.get('workspace'), str) and isinstance(w.get('role'), str)]
                    return {**result, 'verified': True, 'purpose': value['purpose'], **extra}
    except (httpx.HTTPError, ValueError, ResolutionError, TunnelError):
        raise ResolutionError('cannot verify management instance/account; check credentials and the management endpoint') from None
