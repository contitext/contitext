"""Short project names for people; full workspace/project references on the wire.

People type and read ``notes``. Servers always receive ``workspace/notes``.
A short name works when exactly one accessible project on that connection has
it; otherwise the error lists the full references to choose from.
"""
from __future__ import annotations

from collections import Counter

from contitext.resolution import ResolutionError


def short(reference: str) -> str:
    return reference.split("/", 1)[1] if "/" in reference else reference


def display_names(references) -> dict[str, str]:
    """Map each full reference to what people see: its short name when unique."""
    references = list(references)
    counts = Counter(short(r) for r in references)
    return {r: short(r) if counts[short(r)] == 1 else r for r in references}


def resolve(reference: str, references, connection: str) -> str:
    """Return the full reference for what the user typed, or explain the choice."""
    if not isinstance(reference, str) or not reference.strip():
        raise ResolutionError("name a project")
    references = list(references)
    if "/" in reference:
        return reference
    matches = sorted(r for r in references if short(r) == reference)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ResolutionError(f"{connection} has no project named {reference}. "
                              f"List them with: contitext project list --connection {connection}")
    lines = [f"{connection} has {len(matches)} projects named {reference}; use the full name:"]
    lines += [f"  {match}" for match in matches]
    raise ResolutionError("\n".join(lines))
