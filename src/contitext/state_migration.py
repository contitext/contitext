"""Explicit legacy outbox migration with unchanged requests/idempotency keys."""
from __future__ import annotations
import asyncio
from pathlib import Path

from contitext.connections import entry_for
from contitext.outbox import atomic_json, digest, private_directory, state_path, sync_directory
from contitext.resolution import (ResolutionError, connection_key, load_connection,
                                  load_mappings, mapping_lock, read_local_json)
from contitext.routes import guard
from contitext.session_client import call, connect


def receipt_path(directory, connection, scope):
    return directory/(digest([connection_key(connection),scope])+'.migration.json')


def blocked(directory, connection, scope):
    path=receipt_path(directory,connection,scope)
    if path.exists() or path.is_symlink():
        return True
    for receipt in directory.glob('*.migration.json'):
        value=read_local_json(receipt,private=True)
        if (value.get('target')==connection_key(connection) and value.get('binding',{}).get('scope_id')==scope
                and value.get('state')!='complete'):
            return True
    return False


def _candidate(value, old_key, binding):
    if value.get('version')!=1 or value.get('connection')!=old_key or value.get('binding')!=binding:
        raise ResolutionError('legacy candidate does not confirm the current original binding')
    request=value.get('request',{})
    if (request.get('scope_id')!=binding['scope_id'] or request.get('project_id')!=binding['project_id']
            or request.get('agent_id')!=binding['principal_id']
            or request.get('expected_binding_updated_at')!=binding['updated_at']
            or request.get('event_kind')!='checkpoint' or not request.get('idempotency_key')
            or request.get('event_metadata',{}).get('candidate') is not True):
        raise ResolutionError('unverifiable legacy candidate; preserved without migration')


def _copy_state(directory, legacy, target, binding, mappings, output_mappings):
    old_key,new_key=connection_key(legacy),connection_key(target)
    old_path=state_path(directory,legacy,binding['scope_id'])
    new_path=state_path(directory,target,binding['scope_id'])
    receipt=receipt_path(directory,legacy,binding['scope_id'])
    with mapping_lock(directory/'outbox'), mapping_lock(old_path), mapping_lock(new_path):
        state=read_local_json(old_path,private=True)
        if state != {'version':1,'connection':old_key,'binding':binding}:
            raise ResolutionError('legacy saved state does not match the verified current binding')
        new_state={**state,'connection':new_key}
        if new_path.exists() or new_path.is_symlink():
            if read_local_json(new_path,private=True)!=new_state:
                raise ResolutionError('destination state already differs; nothing retargeted')
        mapping=None
        if mappings is not None:
            mapping=load_mappings(mappings,legacy)
            mapping={**mapping,'connection':new_key}
            if output_mappings.exists() or output_mappings.is_symlink():
                if read_local_json(output_mappings,private=True)!=mapping:
                    raise ResolutionError('destination mapping already differs')
        identity={'version':1,'source':old_key,'target':new_key,'binding':binding,
                  'mapping':str(mappings) if mappings else None,
                  'output_mapping':str(output_mappings) if output_mappings else None,
                  'mapping_digest':digest(mapping) if mapping else None}
        if receipt.exists() or receipt.is_symlink():
            manifest=read_local_json(receipt,private=True)
            if any(manifest.get(k)!=v for k,v in identity.items()):
                raise ResolutionError('migration receipt belongs to another destination or binding')
        else:
            entries=[];unresolved=0
            for path in sorted(directory.glob('*.pending.json')):
                value=read_local_json(path,private=True)
                if not isinstance(value.get('binding'),dict):
                    raise ResolutionError('invalid pending binding; preserved without migration')
                if value.get('connection')!=old_key or value.get('binding',{}).get('scope_id')!=binding['scope_id']:
                    continue
                if value.get('binding')!=binding:
                    unresolved+=1
                    continue
                _candidate(value,old_key,binding)
                target_name=digest([new_key,path.name])+'.pending.json'
                entries.append({'source':path.name,'target':target_name,'sha256':digest(value)})
            manifest={**identity,'entries':entries,'unresolved':unresolved,'state':'blocked'}
            # Persist the fence before moving any candidate. Interrupted copies
            # remain retryable; legacy workers cannot deliver after this point.
            atomic_json(receipt,manifest)
        atomic_json(new_path,new_state)
        for item in manifest['entries']:
            if any(Path(item[key]).name!=item[key] for key in ('source','target')):
                raise ResolutionError('invalid migration manifest path')
            source,destination=directory/item['source'],directory/item['target']
            if source.exists() or source.is_symlink():
                value=read_local_json(source,private=True)
                _candidate(value,old_key,binding)
                if digest(value)!=item['sha256']:
                    raise ResolutionError('legacy candidate changed after migration began')
                converted={**value,'connection':new_key}
                if destination.exists() or destination.is_symlink():
                    if read_local_json(destination,private=True)!=converted:
                        raise ResolutionError('destination candidate differs; originals preserved')
                else:
                    atomic_json(destination,converted)
                source.unlink()
                sync_directory(directory)
            elif destination.exists() or destination.is_symlink():
                converted=read_local_json(destination,private=True)
                if converted.get('connection')!=new_key or digest({**converted,'connection':old_key})!=item['sha256']:
                    raise ResolutionError('copied candidate does not match the migration receipt')
            elif manifest['state']!='complete':
                raise ResolutionError('migration candidate is missing; inspect private state')
            # After completion, an acknowledged destination may already be gone.
        if mapping is not None:
            with mapping_lock(output_mappings):
                if output_mappings.exists() or output_mappings.is_symlink():
                    if read_local_json(output_mappings,private=True)!=mapping:
                        raise ResolutionError('destination mapping changed')
                atomic_json(output_mappings,mapping)
        atomic_json(receipt,{**manifest,'state':'complete'})
        return {'migrated':len(manifest['entries']),'unresolved':manifest['unresolved'],
                'source_blocked':True,'identity':target['_contitext'],'binding':binding,
                'receipt':str(receipt),'requests_and_idempotency_keys_preserved':True}


async def migrate(registry, name, legacy_profile, directory, scope, expected_revision, *, mappings=None, output_mappings=None):
    try:
        return await _migrate(registry,name,legacy_profile,directory,scope,expected_revision,
                              mappings=mappings,output_mappings=output_mappings)
    except ResolutionError:
        raise
    except Exception:
        raise ResolutionError('cannot complete state migration; verify identities and binding, then resume the same destination; existing work remains inspectable') from None


async def _migrate(registry, name, legacy_profile, directory, scope, expected_revision, *, mappings=None, output_mappings=None):
    if (mappings is None)!=(output_mappings is None) or mappings is not None and mappings==output_mappings:
        raise ResolutionError('mapping migration requires distinct explicit source/output paths')
    private_directory(directory)
    legacy=load_connection(legacy_profile)
    if '_contitext' in legacy:
        raise ResolutionError('source must be the original unversioned profile')
    _,_,target=entry_for(registry,name)
    # The original endpoint must now prove the enrolled instance and principal.
    # A legacy server with no instance metadata is intentionally unverifiable.
    verified_legacy={**legacy,'_contitext':target['_contitext']}
    async with asyncio.timeout(30):
        async with connect(verified_legacy) as original, connect(target) as client:
            binding=await call(original,'project_current',{'scope_id':scope})
            if binding['updated_at']!=expected_revision:
                raise ResolutionError('original binding revision does not match confirmation')
            async with guard(client,target,scope,binding=binding):
                return _copy_state(directory,legacy,target,binding,mappings,output_mappings)


def add_arguments(actions):
    parser=actions.add_parser('migrate-state',description='Explicitly migrate legacy private pending state after identity and binding verification.')
    parser.add_argument('name');parser.add_argument('--legacy-profile',type=Path,required=True)
    parser.add_argument('--state-dir',type=Path,required=True);parser.add_argument('--scope-id',required=True)
    parser.add_argument('--expect-binding-revision',required=True)
    parser.add_argument('--mappings',type=Path);parser.add_argument('--output-mappings',type=Path)


def manage(args):
    return asyncio.run(migrate(args.connections_file,args.name,args.legacy_profile,args.state_dir,
        args.scope_id,args.expect_binding_revision,mappings=args.mappings,output_mappings=args.output_mappings))
