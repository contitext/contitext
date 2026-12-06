"""Check local Markdown link targets for changed, non-historical documentation."""
import argparse
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


def check(root, paths):
    failures=[]
    for name in paths:
        path=root/name
        if path.suffix!='.md' or not path.is_file():continue
        content=re.sub(r'```[\s\S]*?```','',path.read_text())
        for target in re.findall(r'(?<!!)\[[^\]\n]+\]\(([^)\n]+)\)',content):
            target=target.split(' "',1)[0].strip('<>')
            parsed=urlsplit(target)
            if parsed.scheme or not parsed.path or parsed.path.startswith('/') or any(c in target for c in '<>{}'):continue
            destination=path.parent/unquote(parsed.path)
            if not destination.exists():failures.append(f'{name}: missing local link {parsed.path}')
    return failures


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--paths',type=Path,required=True);args=parser.parse_args()
    paths=json.loads(args.paths.read_text())
    failures=check(Path('.'),paths)
    if failures:raise SystemExit('\n'.join(failures))
    # Feed explicit files to codespell without shell expansion or option injection.
    import subprocess, sys
    files=[p for p in paths if p.endswith('.md') and Path(p).is_file()]
    if files:subprocess.run([sys.executable,'-m','codespell_lib','--ignore-words-list=assertIn,crate,nd,te,fo,ba,ot,statics,stauts','--',*files],check=True)
