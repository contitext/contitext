"""Opt-in Claude Code acceptance against the same strict four-scenario fixture."""
import os

import pytest

from test_actors import actors
import test_native_codex_acceptance as scenario
from native_claude_harness import NativeClaude, ClaudeReport

pytestmark = pytest.mark.skipif(os.environ.get('CONTITEXT_NATIVE_CLAUDE') != '1',
                                reason='explicit installed native Claude acceptance only')


def test_native_claude_routing_recovery_sharing_and_erasure(actors, migrated_database_url, monkeypatch, tmp_path):
    monkeypatch.setattr(scenario, 'NativeCodex', NativeClaude)
    monkeypatch.setattr(scenario, 'Report', ClaudeReport)
    scenario.test_native_routing_recovery_sharing_and_erasure(actors, migrated_database_url, monkeypatch, tmp_path)
