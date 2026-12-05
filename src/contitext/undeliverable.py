"""Keep permanently undeliverable writes private and pinned to their origin."""
from datetime import datetime, timezone
from pathlib import Path
import os

from contitext.outbox import atomic_json, private_directory, sync_directory
from contitext.resolution import ResolutionError, mapping_lock, read_local_json, connection_key

REASONS = {'connection_removed', 'project_deleted', 'access_revoked'}


def register(connection, directory):
    source = connection.get('_contitext_path')
    if not source:
        return
    directory = private_directory(directory)
    path = Path(source).parent/'outbox-directories.json'
    with mapping_lock(path):
        data = read_local_json(path,private=True) if path.exists() else {'version':1,'directories':[]}
        if data.get('version') != 1 or not isinstance(data.get('directories'),list) or len(data['directories'])>1000:
            raise ResolutionError('invalid outbox directory index')
        if str(directory) not in data['directories']:
            data['directories'].append(str(directory)); atomic_json(path,data)


def directories(registry, extra=()):
    path = registry.parent/'outbox-directories.json'
    values = read_local_json(path,private=True)['directories'] if path.exists() else []
    if not isinstance(values,list) or len(values)>1000:
        raise ResolutionError('invalid outbox directory index')
    return sorted({Path(value) for value in [*values,*extra]},key=str)


def move(directory, *, key, reason, project=None, scope=None):
    if reason not in REASONS:
        raise ValueError('unsupported undeliverable reason')
    private_directory(directory)
    target = directory/'undeliverable'
    target.mkdir(mode=0o700,exist_ok=True)
    private_directory(target)
    moved = 0
    with mapping_lock(directory/'outbox'):
        for path in sorted(directory.glob('*.pending.json')):
            value = read_local_json(path,private=True)
            if value.get('connection') != key:
                continue
            binding = value.get('binding',{})
            if project is not None and binding.get('project_id') != project:
                continue
            if scope is not None and binding.get('scope_id') != scope:
                continue
            destination = target/path.name
            reason_path = target/(path.stem+'.reason.json')
            if destination.exists() or destination.is_symlink():
                if read_local_json(destination,private=True) != value:
                    raise ResolutionError('undeliverable write conflicts with an existing candidate; original retained')
            atomic_json(reason_path, {'reason':reason,'moved_at':datetime.now(timezone.utc).isoformat(),
                'source':str(path),'connection':key,'project_id':binding.get('project_id')})
            # The original complete JSON is moved unchanged, never reconstructed.
            os.replace(path,destination)
            sync_directory(target);sync_directory(directory)
            moved += 1
    return moved


def report(directory):
    target=directory/'undeliverable'
    if not target.exists():return {'count':0,'directory':str(target),'reasons':{}}
    private_directory(target)
    reasons={}
    for path in target.glob('*.reason.json'):
        value=read_local_json(path,private=True)
        reason=value.get('reason','unknown')
        if reason not in REASONS:reason='unknown'
        reasons[reason]=reasons.get(reason,0)+1
    return {'count':sum(1 for _ in target.glob('*.pending.json')),'directory':str(target),'reasons':reasons}


def all_reports(registry):
    values=[]
    for directory in directories(registry):
        try:values.append(report(private_directory(directory)))
        except (OSError,ResolutionError):values.append({'directory':str(directory),'unavailable':True})
    return values


def retired(profile):
    directory=Path(profile).parent/'retired-connections'
    if not directory.exists():return None
    private_directory(directory)
    for path in directory.glob('*.json'):
        value=read_local_json(path,private=True)
        if value.get('profile')==str(profile):return value
    return None
