#!/usr/bin/env python3
"""Adapt the pinned tap rehearsal to additive schema migrations.

The rehearsal runs against a disposable database in CI. Installing/upgrading the
formula itself must never run a migration against a user's database.
"""
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text()
replacements = {
    '"$python" "$GITHUB_WORKSPACE/scripts/data_snapshot.py" "$root/before.json"':
        '"$cli" --env-file "$root/private.env" upgrade-check --snapshot "$root/before.json"',
    '"$cli" --env-file "$root/private.env" doctor':
        '"$cli" --env-file "$root/private.env" migrate\n"$cli" --env-file "$root/private.env" doctor',
    '"$python" "$GITHUB_WORKSPACE/scripts/data_snapshot.py" "$root/after.json"\ncmp "$root/before.json" "$root/after.json"':
        '"$cli" --env-file "$root/private.env" upgrade-check --compare "$root/before.json"',
}
for before, after in replacements.items():
    if source.count(after) == 1:
        continue  # A previous stable release already updated this rehearsal.
    if source.count(before) != 1:
        raise SystemExit('Pinned acceptance script changed; review migration rehearsal before updating.')
    source = source.replace(before, after)
path.write_text(source)
