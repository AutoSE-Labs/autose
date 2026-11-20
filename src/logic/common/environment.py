"""The environment AutoSE gives the commands it runs (DR-073).

AutoSE is often started from a shell that already carries its own settings:
``autose-go`` exports ``AUTOSE_PROVIDER``, ``AUTOSE_BASE_URL``,
``AUTOSE_MODEL`` and ``AUTOSE_CONTEXT_LIMIT``, and occasionally somebody runs
the test suite with one of them exported by hand. Those variables configure
*AutoSE*. A command AutoSE starts — a test suite, a build, git, a watcher the
user wrote — is somebody else's program, and inheriting them changes what it
does: this repository's own suite went three red because the config tests read
``AUTOSE_CONTEXT_LIMIT`` from the shell that launched it.

So every child gets a copy of this process's environment with the ``AUTOSE_``
names removed. The rule is the prefix, not the list of names ``config.py``
reads today: a variable added there later cannot silently start leaking.

What is *not* stripped is everything a program legitimately needs from the
shell it was started in — ``PATH``, ``HOME``, a virtualenv's activation, a
``CI`` flag, each provider's own key. Only AutoSE's own namespace is removed.
"""

from __future__ import annotations

import os

__all__ = ["AUTOSE_PREFIX", "child_environment"]

#: The namespace AutoSE's own settings live in, in the case ``config.py`` reads
#: them. Compared against the uppercase form of each name: ``os.environ`` is
#: case-insensitive on Windows, so ``autose_model`` there *is* that setting.
AUTOSE_PREFIX = "AUTOSE_"


def child_environment(*, unbuffered: bool = False) -> dict[str, str]:
    """This process's environment, without AutoSE's own settings.

    Pass the result as ``env=`` to :mod:`subprocess`. With *unbuffered*, adds
    ``PYTHONUNBUFFERED=1``: a child's output goes to a pipe rather than a
    terminal, and Python then holds what it prints until a buffer fills
    (DR-064).
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(AUTOSE_PREFIX)
    }
    if unbuffered:
        environment["PYTHONUNBUFFERED"] = "1"
    return environment
