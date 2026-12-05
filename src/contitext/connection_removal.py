"""Remove one local enrollment, preserving retired routes and pending writes."""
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
        'server_data_deleted':False}
    if args.dry_run:return preview
    import sys
    print(json.dumps(preview,indent=2),file=sys.stderr)
    confirm_exact(name,args.confirm)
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
        candidate_digest=hashlib.sha256(http_token(profile).encode()).digest() if credential else None
        for other,other_entry in registry['connections'].items():
            if other==name:continue
            _,_,other_profile=entry_for(registry_path,other)
            if credential and 'credential_file' in other_profile:
                same_file=Path(other_profile['credential_file']).resolve()==credential.resolve()
                same_token=hashlib.sha256(http_token(other_profile).encode()).digest()==candidate_digest
                if same_file or same_token:shared=True
        if shared:
            warnings.append('Credential is shared with another connection; it was not revoked or deleted. Revoke it only after updating the other connection.')
        elif credential:
            try:
                asyncio.run(inspect_profile(profile,timeout=5))
                revoked=Remote(profile).request('POST','/v1/management/credential/revoke-self').get('revoked') is True
            except (ResolutionError,OSError,ValueError):
                warnings.append('The credential could not be revoked. It remains valid until expiry; revoke it in the instance control panel or ask its operator.')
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
        if credential and not shared:
            # External files may be used by clients outside this registry. The
            # user can explicitly confirm ownership; otherwise retain them.
            if getattr(args,'remove_credential_file',False):
                info=credential.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
                    warnings.append('Credential file was not an exclusively owned private regular file; retained.')
                elif hashlib.sha256(http_token(profile).encode()).digest()!=candidate_digest:
                    warnings.append('Credential file changed during removal; retained.')
                else:credential.unlink()
            else:
                warnings.append('External credential file retained to protect other clients. Remove it only after confirming no other client uses it; --remove-credential-file declares that ownership explicitly.')
    return {**preview,'removed':True,'credential_revoked':revoked,'undeliverable_writes':moved,'warnings':warnings,
        'message':f'Removed the local connection {name}. Nothing on the server was deleted.'}
