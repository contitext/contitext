#!/bin/sh
# Install a Contitext candidate as `contitext-next`, beside any existing install.
#
# Usage: sh scripts/install-next.sh [SOURCE]
#   SOURCE  a wheel file, a source checkout directory, or a pip requirement
#           (default: this checkout).
#
# The candidate gets its own virtual environment and its own CONTITEXT_HOME,
# so the existing `contitext` command, its connections and agent settings are
# never read or changed. Remove the candidate with:
#   rm -rf "$CONTITEXT_NEXT_PREFIX" "$CONTITEXT_NEXT_BIN/contitext-next"
# (and "$CONTITEXT_NEXT_HOME" to discard its connections and state).
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
source=${1:-$(dirname -- "$script_dir")}
prefix=${CONTITEXT_NEXT_PREFIX:-$HOME/.local/share/contitext-next}
bin_dir=${CONTITEXT_NEXT_BIN:-$HOME/.local/bin}
next_home=${CONTITEXT_NEXT_HOME:-$HOME/.contitext-next}
python=${PYTHON:-python3}

for path in "$prefix" "$bin_dir" "$next_home"; do
  case $path in
    /*) ;;
    *) echo "contitext-next: $path must be an absolute path" >&2; exit 2 ;;
  esac
done

"$python" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))' || {
  echo "contitext-next: Python 3.11-3.14 is required (set PYTHON=/path/to/python3)" >&2
  exit 2
}

rm -rf "$prefix.tmp"
"$python" -m venv "$prefix.tmp"
"$prefix.tmp/bin/python" -m pip install --quiet --upgrade pip
"$prefix.tmp/bin/python" -m pip install --quiet "$source"
rm -rf "$prefix"
mv "$prefix.tmp" "$prefix"
# venv scripts embed the temporary path; recreate them at the final location.
"$python" -m venv --upgrade "$prefix" >/dev/null

mkdir -p "$bin_dir" "$next_home"
chmod 700 "$next_home"
wrapper=$bin_dir/contitext-next
cat > "$wrapper.tmp" <<EOF
#!/bin/sh
# Contitext candidate: separate installation and separate CONTITEXT_HOME.
CONTITEXT_HOME='$next_home'
CONTITEXT_PROGRAM=contitext-next
export CONTITEXT_HOME CONTITEXT_PROGRAM
exec '$prefix/bin/python' -m contitext.cli "\$@"
EOF
chmod 755 "$wrapper.tmp"
mv "$wrapper.tmp" "$wrapper"

version=$("$wrapper" --version)
echo "Installed $version as $wrapper"
echo "Candidate state: $next_home (your existing contitext is unchanged)"
case ":$PATH:" in
  *":$bin_dir:"*) ;;
  *) echo "Add $bin_dir to PATH to run contitext-next directly." ;;
esac
