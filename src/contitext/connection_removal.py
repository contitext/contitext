"""Remove one local enrollment, preserving retired routes and pending writes."""
from contitext.cli_output import emit

import asyncio
import hashlib
import json
from pathlib import Path
import os
import stat
from uuid import uuid4

from contitext.connections import entry_for, inspect_profile, load_registry, _write
from contitext.lifecycle_cli import confirm_exact, Remote
from contitext.outbox import atomic_json, private_directory
from contitext.resolution import ResolutionError, mapping_lock, read_local_json, connection_key
from contitext.session_client import http_token
from contitext.undeliverable import directories, move


def credential_rejected(profile):
    """True only when the server itself answers that this credential is not accepted."""
    import httpx
    from contitext.tunnel import TunnelError, endpoint
    try:
        with endpoint(profile,timeout=5) as (url,routing), \
                httpx.Client(trust_env=False,follow_redirects=False,timeout=httpx.Timeout(10,connect=5)) as client:
            response=client.post(url,headers={'Authorization':'Bearer '+http_token(profile),**routing},
                json={'jsonrpc':'2.0','id':1,'method':'ping'})
            return response.status_code==401
    except (httpx.HTTPError,TunnelError,ResolutionError,OSError,ValueError):
        return False


def credential_digest(profile):
    try:
        return hashlib.sha256(http_token(profile).encode()).digest()
    except (ResolutionError, OSError):
        # Losing local authentication must not make an enrollment irremovable.
        return None


def remove(args):
    registry_path=args.connections_file
    name,entry,profile=entry_for(registry_path,args.name)
    identity=profile['_contitext'];key=connection_key(profile)
    directory=registry_path.parent/'.contitext-routes'
    routes=[]
    if directory.exists():
        private_directory(directory)
        for path in sorted(directory.glob('*.json')):
            value=read_local_json(path,private=True)
            if value.get('identity')==identity:routes.append((path,value))
    preview={'connection':name,'conversation_routes':[{'scope_id':v['scope_id'],'project_id':v['binding']['project_id']} for _,v in routes],
        'server_data_deleted':False,'credential_will_be_revoked':'credential_file' in profile and 'url' in profile}
    if args.dry_run:return preview
    if args.confirm is None:
        emit(args, preview, preview=True)
    confirm_exact(name,args.confirm,noun='connection name')
    warnings=[];revoked=False
    credential=Path(profile['credential_file']) if 'credential_file' in profile else None
    shared=False
    # Recheck the current registry under its lock before any credential revocation.
    with mapping_lock(registry_path):
        registry=load_registry(registry_path)
        if registry['connections'].get(name)!=entry:
            raise ResolutionError('connection changed; review removal again')
        current_routes=[]
        if directory.exists():
            for path in sorted(directory.glob('*.json')):
                value=read_local_json(path,private=True)
                if value.get('identity')==identity:current_routes.append((path,value))
        if current_routes!=routes:
            raise ResolutionError('conversation routes changed; review removal again')
        candidate_digest=credential_digest(profile) if credential else None
        sharing_unknown=False
        if candidate_digest is not None:
            for other in registry['connections']:
                if other==name:continue
                try:
                    _,_,other_profile=entry_for(registry_path,other)
                except (ResolutionError,OSError):
                    sharing_unknown=True
                    continue
                if 'credential_file' in other_profile:
                    other_digest=credential_digest(other_profile)
                    if other_digest is None:
                        sharing_unknown=True
                    elif other_digest==candidate_digest:
                        shared=True
        if shared:
            warnings.append('Credential is shared with another connection; it was not revoked or deleted. Revoke it only after updating the other connection.')
        elif credential and candidate_digest is None:
            warnings.append('The local credential is unavailable; it could not be revoked and any remaining credential file was retained. The server credential may remain valid until expiry; revoke it in the instance control panel or ask its operator.')
        elif sharing_unknown:
            warnings.append('Other connection credentials could not be verified; this credential was not revoked or deleted to avoid disrupting them. Confirm their credentials before revoking this one in the instance control panel.')
        elif credential:
            try:
                asyncio.run(inspect_profile(profile,timeout=5))
                revoked=Remote(profile).request('POST','/v1/management/credential/revoke-self').get('revoked') is True
            except (ResolutionError,OSError,ValueError):
                if credential_rejected(profile):
                    warnings.append('The server no longer accepts this credential (already revoked or expired); there was nothing left to revoke.')
                else:
                    warnings.append('The server could not be reached, so the credential was not revoked. It may still be valid until expiry; '
                                    'revoke it in the instance control panel or ask its operator.')
        else:
            warnings.append('This stdio credential cannot be revoked through a management endpoint. Revoke it in the original instance; it may remain valid until expiry.')
        retired_dir=registry_path.parent/'retired-connections'
        retired_dir.mkdir(mode=0o700,exist_ok=True);private_directory(retired_dir)
        atomic_json(retired_dir/(identity['connection_id']+'.json'),{'version':1,'identity':identity,
            'profile':entry['profile'],'connection':key,'reason':'connection_removed'})
        moved=0
        for state_dir in directories(registry_path,getattr(args,'state_dir',()) or ()):
            if state_dir.exists():moved+=move(state_dir,key=key,reason='connection_removed')
        # A removed route remains a tombstone. No default can silently replace it.
        for path,_ in routes:
            with mapping_lock(path):
                value=read_local_json(path,private=True)
                if value.get('identity')==identity:
                    value.update(retired='connection_removed',revision=str(uuid4()))
                    atomic_json(path,value)
        del registry['connections'][name]
        if registry['default']==identity['connection_id']:registry['default']=None
        _write(registry_path,registry)
        profile_path=Path(entry['profile'])
        if profile_path.parent!=registry_path.parent:
            warnings.append('External profile file was retained; the registry entry has been removed.')
        else:
            current=read_local_json(profile_path,private=True)
            if current.get('identity')==identity:profile_path.unlink()
        if credential and candidate_digest is not None and not shared and not sharing_unknown:
            # External files may be used by clients outside this registry. The
            # user can explicitly confirm ownership; otherwise retain them.
            if getattr(args,'remove_credential_file',False):
                try:
                    info=credential.lstat()
                    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
                        warnings.append('Credential file was not an exclusively owned private regular file; retained.')
                    elif credential_digest(profile)!=candidate_digest:
                        warnings.append('Credential file changed during removal; retained.')
                    else:credential.unlink()
                except FileNotFoundError:
                    pass  # Already absent; the enrollment is still removed.
                except OSError:
                    warnings.append('Credential file could not be deleted; the local connection was removed. Remove the file after checking its permissions and other clients.')
            elif revoked:
                warnings.append(f'The revoked credential file was kept at {credential}; it no longer works. '
                                'Delete it when you like, or add --remove-credential-file next time.')
            else:
                warnings.append('External credential file retained to protect other clients. Remove it only after confirming no other client uses it; --remove-credential-file declares that ownership explicitly.')
    return {**preview,'removed':True,'credential_revoked':revoked,'undeliverable_writes':moved,'warnings':warnings,
        'message':f'Removed the connection {name} from this computer.'
            +(' Its credential is revoked on the server, so it stops working everywhere it was used.' if revoked else '')
            +' Projects and data on the server were not touched.'}
