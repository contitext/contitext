#!/usr/bin/env python3
"""Adapt the pinned tap rehearsal to additive schema migrations.

The rehearsal runs against a disposable database in CI. Installing/upgrading the
formula itself must never run a migration against a user's database.
"""
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text()
client_config = '"$cli" client-config --config-file "$root/private.env" --executable "$cli" > "$root/client.json"'
# Public baselines before 0.12 emit JSON but do not accept --json. Clean installs
# and later baselines require explicit machine output. Inspect only help options,
# never try parsing a command's human output or rerun a failed operation.
json_client_config = '''client_config_help="$("$cli" client-config --help)"
if [[ "$client_config_help" == *"--json"* ]]; then
  "$cli" client-config --json --config-file "$root/private.env" --executable "$cli" > "$root/client.json"
else
  "$cli" client-config --config-file "$root/private.env" --executable "$cli" > "$root/client.json"
fi'''
replacements = {
    client_config: json_client_config,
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
