#!/usr/bin/env python3
"""Source-tree compatibility entry point; implementation ships in the wheel."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from contitext import agent_jsonc as implementation

def __getattr__(name):
    return getattr(implementation, name)

sys.modules[__name__] = implementation
