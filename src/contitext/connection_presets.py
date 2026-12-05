"""Packaged public enrollment data; no Core special cases or automatic network."""
from importlib.resources import files
import json
from urllib.parse import urlsplit
from uuid import UUID

from contitext.resolution import ResolutionError, validate_transport


def official_definition():
    data = json.loads(files('contitext').joinpath('connection_presets.json').read_text())['contitext-cloud']
    url = urlsplit(data['url'])
    if (url.scheme != 'https' or url.hostname != data['hostname'] or url.port not in (None, 443)
            or url.username or url.password or url.query or url.fragment or url.path != '/mcp'):
        raise ResolutionError('invalid packaged official connection definition')
    if data['instance_id'] is not None:
        data['instance_id'] = str(UUID(data['instance_id']))
    return data


def is_official(profile):
    definition = official_definition()
    url = urlsplit(profile.get('url', ''))
    return bool(definition['instance_id'] and
                profile.get('_contitext', {}).get('instance_id') == definition['instance_id'] and
                url.scheme == 'https' and url.hostname == definition['hostname'] and
                url.port in (None, 443) and not url.username and not url.password)


async def enroll_preset(path, args):
    from contitext.connections import _name, _uuid, enroll_transport, inspect_profile
    _name(args.name)
    definition = official_definition()
    if not definition['instance_id']:
        raise ResolutionError('official preset unavailable: production instance identity has not been confirmed in this build')
    if args.expect_instance and _uuid(args.expect_instance) != definition['instance_id']:
        raise ResolutionError('the official instance pin cannot be overridden')
    if args.credential_file is None:
        raise ResolutionError('--preset requires --credential-file /absolute/private/credential.json')
    transport = validate_transport({'url': definition['url'], 'credential_file': str(args.credential_file)})
    identity = await inspect_profile(transport, args.timeout)
    if not identity['verified'] or identity['instance_id'] != definition['instance_id']:
        raise ResolutionError('official instance identity mismatch; connection was not enrolled')
    principal = args.expect_principal or identity['principal_id']
    result = await enroll_transport(path, args.name, transport, definition['instance_id'], principal, timeout=args.timeout)
    return {**result, 'official': True, 'account': principal}
