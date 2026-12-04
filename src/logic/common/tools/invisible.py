"""Name the invisible characters in text a model is shown (DR-085).

A tool result shows a left-to-right mark or a no-break space as nothing, or as
a plain space, so a pattern written from what the model read silently misses
every line that holds one. One sentence naming them, with where the first one
is, lets the model write the pattern that matches.
"""

from __future__ import annotations

import unicodedata
from collections import Counter

__all__ = ["invisible_note"]

# Spaces that look like U+0020 but are not; everything in category Cf (marks,
# joiners, zero-width characters, the BOM) is caught by category.
_LOOKALIKE_SPACES = {" ", " ", " ", "　"}
_MAX_NAMED = 3


def _is_invisible(ch: str) -> bool:
    return ch in _LOOKALIKE_SPACES or (ord(ch) > 127 and unicodedata.category(ch) == "Cf")


def invisible_note(text: str, first_line: int = 1) -> str:
    """Return a note naming invisible characters in *text*, or "" if none.

    *first_line* is the line number of the first line of *text*, so the note
    can point at the right line of a file shown from the middle.
    """
    counts = Counter(ch for ch in text if _is_invisible(ch))
    if not counts:
        return ""
    names = ", ".join(
        f"U+{ord(ch):04X} {unicodedata.name(ch, 'unnamed').lower()} ({n}x)"
        for ch, n in counts.most_common(_MAX_NAMED)
    )
    first = min(text.find(ch) for ch in counts)
    line = first_line + text.count("\n", 0, first)
    start = text.rfind("\n", 0, first) + 1
    before = text[max(start, first - 12) : first]
    return (
        f"\n\n[Note: this text holds characters that do not show: {names}. "
        f"The first is on line {line}, right after {before!r}. "
        f"A pattern that should match those lines must allow for them, "
        f"e.g. {_escape(counts.most_common(1)[0][0])}? in a regex.]"
    )


def _escape(ch: str) -> str:
    return f"\\u{ord(ch):04x}"
