# DR-074: File Names Match Ignoring Case, on Every Platform

- **Status:** Accepted
- **Date:** 2026-11-20
- **Decision owners:** AutoSE maintainers
- **Scope:** `src/logic/common/tools/filesystem.py`. A new private helper, `_matches_name`, is used by `find_files`' `name_pattern` and by `_search_candidates`, which applies `search_files`' `file_pattern`. What is skipped, the order of results and the result text are unchanged. `list_files`' `pattern` is not covered — see the alternatives. Fixes `docs/PROBLEMS.md` P14.

## Context

**The observation.** A person typed `problems.md`. The file was `docs/PROBLEMS.md`. `find_files("problems.md")` and `find_files("problem*")` both returned "No files matching 'problems.md' under ." and "No files matching 'problem*' under .", so the run spent six tool calls locating the file by listing directories by hand, and the session's later turns searched for it again. Reproduced on this commit:

```
find_files("problems.md")                  -> No files matching 'problems.md' under .
find_files("problem*")                     -> No files matching 'problem*' under .
search_files("value", file_pattern="*.PY") -> No matches for 'value' in .
find_files("PROBLEMS.md")                  -> docs/PROBLEMS.md
```

**Why.** `find_files` filtered with `fnmatch.fnmatch(path.name, name_pattern)` and `_search_candidates` with `fnmatch.fnmatch(filename, file_pattern)`. `fnmatch` folds case only through `os.path.normcase`, and `posixpath.normcase` is the identity function: it folds case only on Windows. So on macOS and Linux a name pattern matched case-sensitively, while the disk the user was looking at — the Mac's own, in the run above — ignores case.

**Half of `search_files` was already case-insensitive.** Its text argument compiles with `re.compile(text, re.IGNORECASE)`, so a search found `Problem` when asked for `problem`, while the same call's `file_pattern` did not find `PROBLEMS.md` when asked for `*.md` in the wrong case. Two halves of one call disagreed.

**The file names are typed by a model, not chosen from a list.** The tool description says "Glob matched against the filename, e.g. '*.py'." A model writes that pattern from memory of a path it saw, or of a name a person mentioned, and the case it guesses is not information the tool has any reason to depend on. `problems.md` names exactly one file on a case-ignoring disk.

## Decision

**One helper, both call sites, case folded on both sides on every platform.**

```python
def _matches_name(name: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(
        name.casefold(), pattern.casefold()
    )
```

**The exact match is kept as well, so folding only ever adds matches.** Folding alone loses two kinds of name an exact match found: a character class about case, such as `[!a-z]*` for `Foo.py` (folded, `foo.py` starts with a lowercase letter), and a letter that folds to more than one, such as `ß`, which folds to `ss`, so `?.txt` no longer matches `ß.txt`. Neither appeared in about 180 logged `list_files` and `find_files` calls, but trying the exact match first costs one string comparison per file and removes any case in which the change finds fewer files than before.

- `find_files`: `and fnmatch.fnmatch(path.name, name_pattern)` becomes `and _matches_name(path.name, name_pattern)`.
- `_search_candidates`: `if fnmatch.fnmatch(filename, file_pattern):` becomes `if _matches_name(filename, file_pattern):`.

`fnmatchcase` is used rather than `fnmatch` because `fnmatch` re-applies `os.path.normcase` to both arguments, which is the platform-dependent fold that caused this. Folding explicitly and then calling `fnmatchcase` makes the behaviour the same on Windows, macOS and Linux rather than an accident of which `os.path` is loaded.

**Nothing else in either function changes.** `_SKIP_DIRECTORIES` and `_is_skipped`, the `sorted(...)` result order, the `"No files matching '<pattern>' under <directory>"` and `"No matches for '<text>' in <directory>"` texts, and the `path:line: text` result format are all as they were. A pattern that matches nothing still says so.

**The tool descriptions needed no correction.** `src/logic/common/tools/__init__.py` describes `file_pattern` as "Glob restricting which files are searched (default '*')" and `name_pattern` as "Glob matched against the filename, e.g. '*.py'." Neither states any case behaviour, and `SHARED_PROMPT` in `src/logic/workflows/prompts.py` says nothing about case either, so nothing they claim became false. They are not amended to say "case-insensitive": the first tool result demonstrates it, and a description is re-sent on every call of every round.

## Consequences

### Positive

- `find_files("problems.md")`, `find_files("problem*")` and `search_files(..., file_pattern="*.PY")` find the file that is there. The six-call hunt in the run above does not happen, and neither does the later session's re-search for the same file.
- The tool now agrees with the disk the user is looking at. On macOS and Windows, `docs/PROBLEMS.md` is the file `problems.md` names; the tool no longer disagrees with `open()`.
- Both halves of `search_files` ignore case on the same terms: the text regex already did, and now the file pattern does too.
- One helper, so a third name-matching caller is consistent with these two by construction rather than by copy.

### Negative

- A workspace holding both `README.md` and `readme.md` now returns both for either spelling; before, each spelling returned exactly one. Both results are correct answers to the question asked — the names are matches — but a model that assumed one result per spelling now gets two. Nothing in the codebase or its tests relies on the distinction: the repository has no two names differing only in case.
- A model that resends the same search with different case is not stopped by the repeat guard: `_PATH_ARGUMENT_NAMES` in `src/logic/common/agent.py` deliberately excludes `name_pattern` and `file_pattern` from its normalisation, so `find_files("PROBLEMS.md")` after `find_files("problems.md")` is a new call. It is a new call that now returns the same result immediately, which is the outcome that ends such a retry; DR-030's `_MAX_STALLED_ROUNDS` guard is still what ends a model that does not stop.

## Alternatives considered

- **Fall back to ignoring case only when the exact match finds nothing.** Run the case-sensitive match first, and only if it returns nothing, walk again ignoring case. Rejected. It costs two walks on every miss — and a miss is the common case for a name pattern, which is why the tool exists — to avoid a second result in a workspace with two names differing only in case, which this repository does not have. It invents a precedence rule (`readme.md` beats `README.md` for the spelling that is exact) that no result text explains, so the model cannot tell which rule produced what it sees. And it leaves the wildcard half behaving differently run to run: `problem*` finds `PROBLEMS.md` only on the second attempt, so a retry changes the answer, which is exactly the behaviour that taught the model in the observed run to keep retrying. A name either matches or it does not; one rule is simpler than an order of rules.
- **Fold with `os.path.normcase`.** The one-line change — `fnmatch.fnmatch(os.path.normcase(name), os.path.normcase(pattern))`. Correct on Windows only, which is the bug being fixed, and it would leave macOS and Linux exactly as broken as they are.
- **`re.IGNORECASE` on `fnmatch.translate(pattern)`.** Compile the translated pattern with `re.IGNORECASE`. Same outcome, and it would need a compiled-matcher cache to avoid recompiling the pattern once per file in a walk, which is more machinery than folding two strings. `casefold()` also reads as what it is at the call site.
- **Also make `list_files`' `pattern` ignore case.** `list_files` has the same defect — `list_files(".", "*.MD", recursive=True)` returns "No files matching '*.MD' in ." — but through a different mechanism: it passes the pattern into `pathlib`'s `glob`/`rglob`, which has no case-folding switch. Covering it means replacing both walks with a filter, a larger change than the one requested, on a path the observed run did not fail on. Left as a separate change; a workspace wanting it should open a DR that supersedes this Scope line.
- **Say "case-insensitive" in the two tool schemas.** Every tool description is re-sent on every round of every stage, which counts most on the small local models AutoSE targets (DR-015), and the fact is demonstrated by the first result the tool returns. Not worth the tokens, and the descriptions were not inaccurate without it.
