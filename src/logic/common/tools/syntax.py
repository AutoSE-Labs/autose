"""Whether a Python file the model just wrote still parses (DR-085).

A small model's edit can leave a file it never runs again unparseable: one
qwen3.5-4b run ended with ``agent.py`` failing on an unmatched ``)`` and
reported the work done. Saying so in the write's own result lets the model fix
it while it still knows what it changed. The write itself still happens; this
only reports.
"""

from __future__ import annotations

import warnings
from pathlib import Path


def python_problem(target: Path, text: str) -> str:
    """A sentence to append to a write's result, or ``""`` when all is well."""
    if target.suffix != ".py":
        return ""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text, str(target), "exec", dont_inherit=True)
    except SyntaxError as exc:
        where = f" at line {exc.lineno}" if exc.lineno else ""
        return (
            f". Warning: {target.name} no longer parses as Python "
            f"(SyntaxError{where}: {exc.msg}); fix it before going on"
        )
    except (ValueError, MemoryError, RecursionError):
        return ""
    return ""
