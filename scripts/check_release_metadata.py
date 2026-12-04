"""Require dated release notes and finalized documentation before publication."""
import argparse
from datetime import date
from pathlib import Path
import re
import tomllib


def check(root: Path, tag: str):
    version = tomllib.loads((root / 'pyproject.toml').read_text())['project']['version']
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or tag != 'v' + version:
        raise ValueError('release tag must match the stable package version')
    text = (root / 'CHANGELOG.md').read_text()
    headings = re.findall(r'^## (.+)$', text, re.M)
    matching = [h for h in headings if re.search(r'(?<![\w.])' + re.escape(version) + r'(?![\w.])', h)]
    if len(matching) != 1 or not (match := re.fullmatch(re.escape(version) + r' — (\d{4}-\d{2}-\d{2})', matching[0])):
        raise ValueError('date the release CHANGELOG entry before tagging: ## VERSION — YYYY-MM-DD')
    date.fromisoformat(match[1])
    # Ignore historical/future versions, but catch both "unreleased VERSION"
    # and "VERSION candidate", including Markdown emphasis and wrapped lines.
    target = r'(?<![\w.])v?' + re.escape(version) + r'(?!\.\d|[\w+-])'
    separator = r'[\s\u2014\u2013:-]+'
    unfinished = re.compile(
        r'\bunreleased' + separator + r'(?:Contitext\s+)?' + target
        + '|' + target + separator + r'(?:release\s+)?(?:candidate|unreleased)\b',
        re.IGNORECASE,
    )
    for path in [root / 'README.md', *sorted((root / 'docs').rglob('*.md'))]:
        if not path.is_file():
            continue
        prose = re.sub(r'[`*_]', '', path.read_text())
        if unfinished.search(prose):
            raise ValueError(f'finalize current release wording in {path.relative_to(root)}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    check(Path(__file__).resolve().parents[1], args.tag)
