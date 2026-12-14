"""Guard the checked-in ``.env.example`` against drift and malformed content.

``.env.example`` is where a new deployment learns which settings exist, so every
field of :class:`app.config.Settings` should be listed there.  The file has
shipped with unresolved merge-conflict markers before, which is why its format
is checked too.
"""

import re
from pathlib import Path

from app.config import Settings

ENV_EXAMPLE_PATH = Path(__file__).resolve().parents[1] / ".env.example"

# A bare KEY=value assignment, with any value (quoted or not).
_ASSIGNMENT = re.compile(r"[A-Z][A-Z0-9_]*=.*")


def test_env_example_contains_only_assignments_and_comments():
    """Every non-empty line is either a comment or a KEY=value assignment."""
    for number, line in enumerate(ENV_EXAMPLE_PATH.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        assert _ASSIGNMENT.fullmatch(stripped), f".env.example line {number} is not a KEY=value assignment: {line!r}"


def test_env_example_documents_every_setting():
    """Every Settings field has a matching entry in .env.example."""
    text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
    documented = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))
    undocumented = sorted(name.upper() for name in Settings.model_fields if name.upper() not in documented)
    assert not undocumented, f"settings missing from .env.example: {', '.join(undocumented)}"
