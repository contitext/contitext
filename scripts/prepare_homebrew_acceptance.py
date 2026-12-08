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
    if source.count(after) == 1 or 'credential import-config' in source:
        continue  # A previous stable release already updated this rehearsal.
    if source.count(before) != 1:
        raise SystemExit('Pinned acceptance script changed; review migration rehearsal before updating.')
    source = source.replace(before, after)

# 0.13 refuses configuration-file tokens. After upgrading, follow the documented
# step: compare the data first, import the tokens once, then use a copy of the
# configuration without CONTITEXT_AUTH_TOKENS/CONTITEXT_AUTH_MODE. The original
# files stay untouched, as the rehearsal checks.
after_upgrade = '''"$cli" --env-file "$root/private.env" migrate
"$cli" --env-file "$root/private.env" doctor
"$cli" --env-file "$root/private.env" upgrade-check --compare "$root/before.json"
"$cli" --env-file "$root/private.env" mcp-smoke
"$python" "$(brew --prefix contitext)/share/contitext/scripts/check_hook_installation.py" --connection "$root/client.json" '''
imported = '''"$cli" --env-file "$root/private.env" migrate
grep -vE '^(CONTITEXT_AUTH_TOKENS|CONTITEXT_AUTH_MODE)=' "$root/private.env" > "$root/private-0.13.env"
chmod 600 "$root/private-0.13.env"
"$cli" --env-file "$root/private-0.13.env" upgrade-check --compare "$root/before.json"
"$cli" --env-file "$root/private.env" credential import-config
sed "s#$root/private.env#$root/private-0.13.env#" "$root/client.json" > "$root/client-0.13.json"
"$cli" --env-file "$root/private-0.13.env" doctor
"$cli" --env-file "$root/private-0.13.env" mcp-smoke
"$python" "$(brew --prefix contitext)/share/contitext/scripts/check_hook_installation.py" --connection "$root/client-0.13.json" '''
if source.count(imported) != 1:
    if source.count(after_upgrade) != 1:
        raise SystemExit('Pinned acceptance script changed; review the 0.13 credential import rehearsal before updating.')
    source = source.replace(after_upgrade, imported)
path.write_text(source)
