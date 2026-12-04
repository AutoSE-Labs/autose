"""The validated, batch single-file edit tool (DR-007).

One call carries a target path plus a batch of ``{old_str, new_str}`` pairs —
at most 20 by default, any number where a repo configures ``-1`` (DR-030). The
guarantees DR-007 requires, and what each one buys:

* **Every ``old_str`` must match exactly once against the *original* file.**
  Validating against the original — not against the partially-rewritten
  intermediate — is what makes the result independent of the order the model
  happened to list the edits in.
* **Any problem rejects the whole batch**, leaving the file byte-for-byte
  unchanged. There is no partial application to reason about or clean up.
  The one exception is an entry whose ``old_str`` equals its ``new_str``: it
  is skipped and named in the result, because it changes nothing either way
  (DR-066). A batch of nothing but such entries is still an error.
* **Replacements apply back-to-front** in a single pass, so earlier offsets
  stay valid without bookkeeping.
* **Encoding characteristics survive**: a UTF-8 BOM is preserved, and a
  consistently-CRLF file stays CRLF. A file with mixed endings gets plain
  exact matching and no normalisation, since there is no consistent
  convention to preserve.

There is deliberately no fuzzy matching. A stale read should fail loudly here
rather than land a plausible-looking edit in the wrong place.
"""

from __future__ import annotations

import codecs
import json
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from ...errors import WorkspaceEscapeError
from ...limits import count_limit
from ..workspace import Workspace
from .syntax import python_problem

__all__ = ["edit_file", "MAX_EDITS_PER_CALL"]

#: Upper bound on replacement pairs in one call (DR-007). ``-1`` accepts a
#: batch of any size (DR-030) — the whole batch is still validated against the
#: original file and still applied atomically, so a larger one is not a weaker
#: guarantee, only a bigger call to get wrong in one go.
MAX_EDITS_PER_CALL = 20


@dataclass(frozen=True)
class _Replacement:
    start: int
    end: int
    new: str
    index: int


def edit_file(
    path: str,
    edits: Sequence[Any] | None = None,
    *,
    workspace: Workspace,
    max_edits_per_call: int | None = MAX_EDITS_PER_CALL,
) -> str:
    """Apply a validated batch of exact replacements to one file."""
    edits = _decoded(edits)
    try:
        target = workspace.resolve(path)
    except WorkspaceEscapeError as exc:
        return f"Error: {exc}"
    if not target.exists():
        from .filesystem import not_found

        return not_found("file", path, workspace)
    if not target.is_file():
        return f"Error: not a file: {path}"

    problem = _validate_batch_shape(edits, max_edits_per_call)
    if problem:
        return problem
    assert edits is not None

    raw = target.read_bytes()
    has_bom = raw.startswith(codecs.BOM_UTF8)
    body = raw[len(codecs.BOM_UTF8) :] if has_bom else raw
    try:
        original = body.decode("utf-8")
    except UnicodeDecodeError:
        return f"Error: file is not valid UTF-8 text: {path}"

    crlf_only = _is_consistently_crlf(original)
    content = original.replace("\r\n", "\n") if crlf_only else original

    planned: list[_Replacement] = []
    skipped: list[int] = []
    for index, edit in enumerate(edits):
        outcome = _plan_replacement(edit, index, content, crlf_only, path)
        if outcome is _NO_OP:
            skipped.append(index)
            continue
        if isinstance(outcome, str):
            return outcome
        assert isinstance(outcome, _Replacement)
        planned.append(outcome)
    if not planned:
        # Nothing in the batch changes anything: still an error, because the
        # model believes it changed the file and has to be told it did not.
        present = all(_text_of(edits[index], crlf_only) in content for index in skipped)
        return _no_change_message(skipped, path, already_present=present)

    ordered = sorted(planned, key=lambda item: item.start)
    for previous, current in pairwise(ordered):
        if current.start < previous.end:
            return (
                f"Error: edits[{previous.index}] and edits[{current.index}] target "
                "overlapping ranges; merge them into one replacement."
            )

    updated = content
    for replacement in reversed(ordered):
        updated = (
            updated[: replacement.start] + replacement.new + updated[replacement.end :]
        )
    if crlf_only:
        updated = updated.replace("\n", "\r\n")

    _write_once(target, updated, has_bom=has_bom)
    message = f"Edited {len(planned)} block(s) in {workspace.display(target)}"
    if skipped:
        names = ", ".join(f"edits[{index}]" for index in skipped)
        message += (
            f" (skipped {names}: old_str and new_str were identical, so "
            "there was nothing to change — do not resend it)"
        )
    return message + python_problem(target, updated)


def _text_of(edit: dict, crlf_only: bool) -> str:
    """The text of a no-op entry, normalised the way the file content is."""
    text = str(edit["old_str"])
    return text.replace("\r\n", "\n") if crlf_only else text


def _no_change_message(skipped: list[int], path: str, *, already_present: bool) -> str:
    """Say a batch changed nothing, and whether that text is already there.

    A small model that sends its finished text again, as old and new, is
    checking its edit landed. "Would make no change" did not tell it so:
    qwen3:8b read it as a failure and alternated between resending the edit it
    had already made and this no-op until the stall guard stopped the stage
    (DR-066). Whether the text is in the file is a fact the tool can state.
    """
    if len(skipped) == 1:
        subject = f"edits[{skipped[0]}] changes nothing: its old_str and new_str are"
    else:
        subject = "No edit in this batch changes anything: each old_str and new_str are"
    if not already_present:
        return (
            f"Error: {subject} identical, and that text is not in {path}. "
            "If you meant to change something, send a new_str that differs."
        )
    return (
        f"Error: {subject} identical, and that text is already in {path}. If "
        "that is the result you want, the edit is already done: do not send it "
        "again, and go on to your next step. If you meant to change it, send a "
        "new_str that differs."
    )


# -- validation ---------------------------------------------------------


def _decoded(edits: Any) -> Any:
    """*edits* sent as JSON text, as a list; anything else unchanged (DR-085).

    qwen3.5-4b sometimes sends the array as a string holding its JSON, and
    was told only that it was not an array, four times in one run. A stray
    closing bracket after a complete array (`[...]}`) is dropped, since what
    precedes it is whole.
    """
    if not isinstance(edits, str) or not edits.lstrip().startswith(("[", "{")):
        return edits
    text = edits.strip()
    try:
        value, end = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return edits
    if text[end:].strip(" \n\t]}"):
        return edits
    if isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else edits


def _undecodable(text: str) -> str:
    """Say where JSON text sent as `edits` stops parsing (DR-085).

    The 4B's JSON breaks on a quote or backslash inside a long regex; told
    only "must be an array", it resent the same text.
    """
    try:
        json.JSONDecoder().raw_decode(text.strip())
    except ValueError as err:
        pos = getattr(err, "pos", 0) or 0
        doc = text.strip()
        where = f" ({getattr(err, 'msg', err)} at character {pos}, right after {doc[max(0, pos - 40) : pos]!r})"
    else:
        where = ""
    return (
        "Error: 'edits' was sent as text, and that text is not a JSON array of "
        f"{{old_str, new_str}} objects{where}. A quote or backslash inside a string "
        "is probably not escaped. Send 'edits' itself as an array, not a string "
        "holding one; a long replacement is easier as several smaller edits."
    )


def _validate_batch_shape(
    edits: Sequence[Any] | None, max_edits_per_call: int | None = MAX_EDITS_PER_CALL
) -> str | None:
    if edits is None:
        return (
            "Error: 'edits' is required — pass an array of "
            "{old_str, new_str} objects, even for a single replacement."
        )
    if isinstance(edits, str) and edits.lstrip().startswith(("[", "{")):
        return _undecodable(edits)
    if isinstance(edits, (str, bytes)) or not isinstance(edits, Sequence):
        return "Error: 'edits' must be an array of {old_str, new_str} objects."
    if not edits:
        return "Error: 'edits' must contain at least one replacement."
    limit = count_limit(max_edits_per_call)
    if limit is not None and len(edits) > limit:
        return (
            f"Error: 'edits' may contain at most {limit} replacements; "
            f"got {len(edits)}. Split the change across calls."
        )
    return None


#: Returned by `_plan_replacement` for an entry whose ``old_str`` equals its
#: ``new_str`` (DR-066). Small models list an unchanged line as an "edit" to
#: say "keep this"; that entry changes nothing whether it is applied or not.
_NO_OP = object()


def _plan_replacement(
    edit: Any, index: int, content: str, crlf_only: bool, path: str
) -> _Replacement | str | object:
    if not isinstance(edit, dict):
        return f"Error: edits[{index}] must be an object with old_str and new_str."
    old = edit.get("old_str")
    new = edit.get("new_str")
    if not isinstance(old, str) or not isinstance(new, str):
        return f"Error: edits[{index}] requires string 'old_str' and 'new_str'."
    if crlf_only:
        old = old.replace("\r\n", "\n")
        new = new.replace("\r\n", "\n")
    if not old:
        return f"Error: edits[{index}].old_str cannot be empty."
    if old == new:
        return _NO_OP

    count = content.count(old)
    if count == 0:
        return (
            f"Error: edits[{index}].old_str was not found in {path}. "
            "Re-read the file — it may have changed since you last read it."
        )
    if count > 1:
        return (
            f"Error: edits[{index}].old_str appears {count} times in {path}; "
            "include more surrounding context to make it unique."
        )
    start = content.index(old)
    return _Replacement(start=start, end=start + len(old), new=new, index=index)


def _is_consistently_crlf(text: str) -> bool:
    """True when every line ending in *text* is CRLF (and there is at least one)."""
    return "\r\n" in text and "\n" not in text.replace("\r\n", "")


def _write_once(target: Path, content: str, *, has_bom: bool) -> None:
    prefix = codecs.BOM_UTF8 if has_bom else b""
    target.write_bytes(prefix + content.encode("utf-8"))
