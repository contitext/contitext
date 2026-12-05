"""Stamp distributions once, retaining the stamp when rebuilding from an sdist."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

from setuptools import build_meta as backend

ROOT = Path(__file__).parent
STAMP = ROOT / 'src/contitext/_build_info.json'


def stamp():
    # Ship exactly the canonical protocol in wheels, including sdist rebuilds.
    (ROOT / 'src/contitext/agent_protocol.md').write_bytes(
        (ROOT / 'integrations/PROJECT-CONTEXT-PROTOCOL.md').read_bytes())
    version = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']
    try:
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT,
            stderr=subprocess.DEVNULL, text=True, timeout=3).strip()
        # A source archive inside another checkout must not inherit that checkout's identity.
        top = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], cwd=ROOT,
            stderr=subprocess.DEVNULL, text=True, timeout=3).strip()
        if Path(top).resolve() != ROOT.resolve() or not re.fullmatch(r'[0-9a-f]{40}', commit):
            raise ValueError('not this checkout')
        dirty = bool(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'],
            cwd=ROOT, stderr=subprocess.DEVNULL, text=True, timeout=3).strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        if STAMP.exists():
            data = json.loads(STAMP.read_text())
            if data['version'] != version:
                raise ValueError('source distribution build version mismatch')
            return
        commit = os.environ.get('CONTITEXT_BUILD_COMMIT')
        if commit is not None and not re.fullmatch(r'[0-9a-f]{40}', commit):
            raise ValueError('CONTITEXT_BUILD_COMMIT must be a full commit SHA')
        dirty = None
    epoch = os.environ.get('SOURCE_DATE_EPOCH')
    built = datetime.fromtimestamp(int(epoch), timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    STAMP.write_text(json.dumps({'version': version, 'commit': commit, 'dirty': dirty,
        'built_at': built.replace(microsecond=0).isoformat().replace('+00:00', 'Z')}, sort_keys=True) + '\n')


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    stamp()
    return backend.build_wheel(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None):
    stamp()
    return backend.build_sdist(sdist_directory, config_settings)


def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    stamp()
    return backend.build_editable(wheel_directory, config_settings, metadata_directory)


get_requires_for_build_wheel = backend.get_requires_for_build_wheel
get_requires_for_build_sdist = backend.get_requires_for_build_sdist
get_requires_for_build_editable = backend.get_requires_for_build_editable
prepare_metadata_for_build_wheel = backend.prepare_metadata_for_build_wheel
prepare_metadata_for_build_editable = backend.prepare_metadata_for_build_editable
