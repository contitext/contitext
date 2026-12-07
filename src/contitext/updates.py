"""Optional public-release checks. Never install, migrate, or restart anything."""
from __future__ import annotations

from contextlib import contextmanager, asynccontextmanager
import asyncio
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from contitext import __version__
from contitext.versioning import RELEASES, upgrade_guidance, version_key

DAY = 86400
URL = 'https://pypi.org/pypi/contitext/json'
MAX_BYTES = 2097152


class CacheNotPrivate(OSError):
    def __init__(self, directory):
        super().__init__(f'update check unavailable: cache directory not private ({directory})')


def _private_fd(path, flags, *, directory=False):
    """Repair only caller-owned real entries; chmod the verified inode, never a symlink."""
    mode = 0o700 if directory else 0o600
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    directory_path = path if directory else path.parent
    flags |= os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0)
    if directory:
        flags |= os.O_DIRECTORY
    fd = None
    try:
        try:
            fd = os.open(path, flags, mode)
        except PermissionError:
            # Owner read permission may also be missing. Do not follow a replaced link.
            info = path.lstat()
            if not kind(info.st_mode) or info.st_uid != os.getuid():
                raise CacheNotPrivate(directory_path)
            os.chmod(path, mode, follow_symlinks=False)
            fd = os.open(path, flags, mode)
        info = os.fstat(fd)
        if not kind(info.st_mode) or info.st_uid != os.getuid():
            raise CacheNotPrivate(directory_path)
        if stat.S_IMODE(info.st_mode) != mode:
            os.fchmod(fd, mode)
            if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                raise CacheNotPrivate(directory_path)
        return fd
    except FileNotFoundError:
        if fd is not None:
            os.close(fd)
        raise
    except (OSError, NotImplementedError):
        if fd is not None:
            os.close(fd)
        raise CacheNotPrivate(directory_path) from None


def _directory(path, *, create=False):
    if create:
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            raise CacheNotPrivate(path) from None
    os.close(_private_fd(path, os.O_RDONLY, directory=True))


def enabled():
    # CI=0 still means a CI marker is present. CI must opt out unconditionally.
    return os.environ.get('CONTITEXT_UPDATE_CHECK', '1').lower() not in {'0', 'false', 'off', 'no'} and not any(
        key in os.environ for key in ('CI', 'GITHUB_ACTIONS', 'GITLAB_CI', 'BUILD_BUILDID', 'JENKINS_URL', 'TF_BUILD'))


def background_enabled():
    """Long-running processes require an explicit opt-in; CLI checks remain available."""
    return enabled() and os.environ.get('CONTITEXT_UPDATE_CHECK', '').lower() in {'1', 'true', 'on', 'yes'}


def cache_path():
    from contitext.user_paths import cache_dir
    directory = Path(os.environ.get('CONTITEXT_UPDATE_CACHE_DIR', str(cache_dir())))
    if not directory.is_absolute():
        raise ValueError('update cache directory must be absolute')
    return directory / 'updates.json'


def child_environment(configured=None):
    """Preserve opt-out/CI for SDK subprocesses without inheriting unrelated secrets."""
    env = dict(configured or {})
    if not enabled():
        env['CONTITEXT_UPDATE_CHECK'] = '0'
    elif 'CONTITEXT_UPDATE_CHECK' in os.environ:
        env.setdefault('CONTITEXT_UPDATE_CHECK', os.environ['CONTITEXT_UPDATE_CHECK'])
    if 'CONTITEXT_UPDATE_CACHE_DIR' in os.environ:
        env.setdefault('CONTITEXT_UPDATE_CACHE_DIR', os.environ['CONTITEXT_UPDATE_CACHE_DIR'])
    return env


def _read(path):
    try:
        fd = _private_fd(path, os.O_RDONLY)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, 'rb') as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError('invalid update cache')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('invalid update cache')
    status = data.get('status', 'not_checked')
    if not isinstance(status, str) or status not in {'not_checked', 'checking', 'checked', 'unavailable'}:
        raise ValueError('invalid update status')
    for key in ('checked_at', 'notified_at'):
        value = data.get(key, 0)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError('invalid update timestamp')
    if data.get('latest') is not None:
        version_key(data['latest'])
    return data


def _write(path, data):
    fd, name = tempfile.mkstemp(prefix='.update-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def locked():
    """Nonblocking interprocess lock; no writable/private cache means no request."""
    import fcntl
    path = cache_path()
    _directory(path.parent, create=True)
    fd = _private_fd(path.with_suffix('.lock'), os.O_CREAT | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield path, _read(path)
    finally:
        os.close(fd)


def fetch_metadata():
    import httpx
    # No cookies, credentials, proxy environment, redirects, local identity or project data.
    with httpx.Client(timeout=2, trust_env=False, follow_redirects=False,
            headers={'User-Agent': 'contitext/' + __version__, 'Accept': 'application/json'}) as client:
        deadline = time.monotonic() + 2
        with client.stream('GET', URL) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes(chunk_size=8192):
                body.extend(chunk)
                if len(body) > MAX_BYTES or time.monotonic() > deadline:
                    raise ValueError('release metadata too large')
    value = json.loads(body)
    releases = value.get('releases') if isinstance(value, dict) else None
    if not isinstance(releases, dict):
        raise ValueError('invalid package release metadata')
    return releases


def fetch_release():
    releases = fetch_metadata()
    eligible = []
    for version, files in releases.items():
        try:
            stable = version_key(version)[3]
        except ValueError:
            continue  # Includes PEP 440 prereleases/dev/post versions outside our SemVer contract.
        if stable and isinstance(files, list) and any(isinstance(file, dict) and
                file.get('yanked') is False and file.get('packagetype') in {'sdist', 'bdist_wheel'} for file in files):
            eligible.append(version)
    if not eligible:
        raise ValueError('no published non-yanked stable package')
    return max(eligible, key=version_key)


def _result(data, *, state=None, error=None):
    # A cached GitHub announcement is not evidence that its package was published.
    latest = data.get('latest') if data.get('source') == URL else None
    cached_status = data.get('status', 'not_checked')
    if latest is None and cached_status == 'checked':
        cached_status = 'not_checked'
    newer = latest is not None and version_key(latest) > version_key(__version__)
    return {'enabled': enabled(), 'status': state or ('update_available' if newer else
        'current' if latest is not None else cached_status),
        'running_version': __version__, 'latest_version': latest,
        'checked_at': data.get('checked_at'), 'check_error': state == 'unavailable' or data.get('status') == 'unavailable',
        'source': URL, 'error': error,
        'release_notes': RELEASES + latest if latest else None,
        'upgrade': upgrade_guidance(target=latest) if newer else None}


def cached():
    if not enabled():
        return _result({}, state='disabled')
    try:
        path = cache_path()
        _directory(path.parent)
        try:
            os.close(_private_fd(path.with_suffix('.lock'), os.O_RDONLY))
        except FileNotFoundError:
            pass
        return _result(_read(path))
    except FileNotFoundError:
        return _result({})
    except CacheNotPrivate as error:
        return _result({}, state='unavailable', error=str(error))
    except (OSError, ValueError, ImportError):
        return _result({}, state='unavailable')


def check(*, fetch=fetch_release, now=None, reservation=None):
    if not enabled():
        return _result({}, state='disabled')
    now = time.time() if now is None else now
    try:
        with locked() as (path, data):
            if reservation is None:
                # A backwards clock must not cause an extra request.
                if 'checked_at' in data and now - data['checked_at'] < DAY:
                    return _result(data)
                data.update(checked_at=now, status='checking')
                data.pop('reservation', None)
                _write(path, data)  # Reserve before I/O, including failed/crashed attempts.
            elif data.pop('reservation', None) != reservation:
                return _result(data)
            else:
                # A detached worker may start much later (sleep/resume or scheduler delay).
                data['checked_at'] = max(now, data.get('checked_at', 0))
                _write(path, data)  # A background reservation may be consumed only once.
            try:
                latest = fetch()
                if not version_key(latest)[3]:
                    raise ValueError('expected stable release')
                data.update(latest=latest, status='checked', source=URL)
            except Exception:
                # No network error strings, response bodies, or URLs enter notices.
                data['status'] = 'unavailable'
            _write(path, data)
            return _result(data)
    except CacheNotPrivate as error:
        return _result({}, state='unavailable', error=str(error))
    except (OSError, ValueError, ImportError):
        return cached()


def schedule():
    """Reserve and detach a bounded check; interactive commands never await a network."""
    if not enabled():
        return
    try:
        with locked() as (path, data):
            now = time.time()
            if 'checked_at' in data and now - data['checked_at'] < DAY:
                return
            reservation = str(uuid4())
            data.update(checked_at=now, reservation=reservation, status='checking')
            _write(path, data)
        subprocess.Popen([sys.executable, '-I', '-m', 'contitext.updates', reservation],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, start_new_session=True)
    except (OSError, ValueError, ImportError):
        pass


def notice(*, now=None):
    """Claim one human notice per cache per day, across processes and restarts."""
    if not enabled():
        return None
    now = time.time() if now is None else now
    try:
        with locked() as (path, data):
            value = _result(data)
            if value['status'] != 'update_available' or ('notified_at' in data and now - data['notified_at'] < DAY):
                return None
            data['notified_at'] = now
            _write(path, data)
            command = value['upgrade']['local_upgrade_command'] or value['upgrade']['command'] or ('see ' + value['upgrade']['documentation'])
            return f"Contitext {data['latest']} is available (running {__version__}); upgrade: {command}"
    except (OSError, ValueError, ImportError):
        return None


def interactive_notice():
    if not (sys.stdout.isatty() and sys.stderr.isatty()):
        return
    if message := notice():
        print(message, file=sys.stderr)
    schedule()


@asynccontextmanager
async def monitoring():
    async def worker():
        while True:
            await asyncio.to_thread(check)
            if sys.stderr.isatty() and (message := notice()):
                print(message, file=sys.stderr)
            await asyncio.sleep(DAY)
    task = asyncio.create_task(worker()) if background_enabled() else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


if __name__ == '__main__':
    if len(sys.argv) == 2:
        check(reservation=sys.argv[1])
