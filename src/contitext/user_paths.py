"""Per-user configuration, state and cache locations.

By default Contitext follows the conventional locations under the user's home
directory. Setting ``CONTITEXT_HOME`` to an absolute directory relocates all of
them below that directory, so a candidate installation (or a test run) can keep
its connections and state completely apart from an existing installation.
"""
from __future__ import annotations

import os
from pathlib import Path

ENVIRONMENT = 'CONTITEXT_HOME'


class UserPathError(ValueError):
    pass


def root() -> Path | None:
    value = os.environ.get(ENVIRONMENT)
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise UserPathError(f'{ENVIRONMENT} must be an absolute directory path')
    return path


def config_dir() -> Path:
    base = root()
    return base / 'config' if base else Path.home() / '.config' / 'contitext'


def state_dir() -> Path:
    base = root()
    return base / 'state' if base else Path.home() / '.local' / 'state' / 'contitext'


def cache_dir() -> Path:
    base = root()
    return base / 'cache' if base else Path.home() / '.cache' / 'contitext'
