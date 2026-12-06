#!/usr/bin/env python3
"""Run the installed operator tool, or test this checkout without replacing clients."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from contitext.cli import main
if __name__ == '__main__':
    main(['server', *sys.argv[1:]])
