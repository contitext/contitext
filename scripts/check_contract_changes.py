"""Require a same-change release note when reviewed integration snapshots change."""
import argparse
import subprocess


def check(paths, added_note=True):
    if any(p.startswith('tests/contracts/') for p in paths) and ('CHANGELOG.md' not in paths or not added_note):
        raise ValueError('Contract snapshots changed without a CHANGELOG entry in the same change.')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--base',required=True);args=parser.parse_args()
    paths=subprocess.check_output(['git','diff','--name-only',args.base,'HEAD'],text=True).splitlines()
    patch=subprocess.check_output(['git','diff','--unified=0',args.base,'HEAD','--','CHANGELOG.md'],text=True)
    added_note=any(line.startswith('+') and not line.startswith('+++') and line[1:].lstrip().startswith(('-', '*')) for line in patch.splitlines())
    try:check(paths,added_note)
    except ValueError as error:raise SystemExit(str(error))
