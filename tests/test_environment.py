"""DR-073: commands AutoSE runs do not inherit AutoSE's own settings.

AutoSE is routinely started from a shell that exports ``AUTOSE_PROVIDER``,
``AUTOSE_BASE_URL``, ``AUTOSE_MODEL`` and ``AUTOSE_CONTEXT_LIMIT`` — that is
how ``autose-go`` launches it. Every child process it starts must be given an
environment without them, or a test suite AutoSE runs reads AutoSE's
configuration instead of its own. That is what made three of this
repository's own tests go red (``docs/PROBLEMS.md`` P7).

Each call site gets its own test, and each of those tests fails if that call
site passes no ``env=``: the assertion is always that a child which prints the
variable finds it unset, while *this* process still has it set.
"""

from __future__ import annotations

import os
import sys

import pytest

from logic.automation import run_watch_command
from logic.common.environment import AUTOSE_PREFIX, child_environment
from logic.common.processes import ProcessManager
from logic.common.repository import run_git
from logic.common.tools.shell import run_command
from tests.support.commands import WINDOWS

#: A variable AutoSE itself reads, and the one P7 was observed through.
_SETTING = "AUTOSE_MODEL"

#: What the parent has, and what nothing AutoSE starts may see.
_PARENT_VALUE = "inherited-from-autose"

#: Reads one environment variable and prints it, or ``unset``.
_READER = "import os, sys; print(os.environ.get(sys.argv[1], 'unset'))"


@pytest.fixture
def reader(tmp_path):
    """Write the one-line reader into *tmp_path*; return a command that runs it.

    A script file rather than ``-c``: no call site's confinement checks then
    see a path in the command text, and the quoting is the same in every
    shell these tests run under.
    """
    (tmp_path / "read_env.py").write_text(_READER + "\n", encoding="utf-8")
    return f"{_python()} read_env.py {_SETTING}"


@pytest.fixture(autouse=True)
def autose_setting_is_set(monkeypatch):
    """This process carries the setting; nothing it starts should see it.

    ``tests/conftest.py`` clears every ``AUTOSE_*`` variable for every test
    (DR-073), so this fixture is what puts the failure mode back afterwards.
    A call site that stops passing ``env=`` lets the child inherit this, and
    its test goes red.
    """
    monkeypatch.setenv(_SETTING, _PARENT_VALUE)


def _python() -> str:
    """This interpreter by name, not path: ``run_command`` refuses a path.

    The name, not ``sys.executable``: every machine that runs these tests has
    an interpreter under this name on ``PATH`` (``tests/support/commands.py``
    relies on the same thing), and a path would be refused by the shell
    tool's confinement checks before the test could assert anything.
    """
    return "python" if WINDOWS else "python3"


# -- R1, R2: the helper itself ----------------------------------------------


def test_child_environment_drops_every_autose_variable():
    environment = child_environment()

    assert os.environ.get(_SETTING) == _PARENT_VALUE  # the parent still has it
    assert not [name for name in environment if name.upper().startswith(AUTOSE_PREFIX)]


def test_child_environment_drops_the_prefix_not_a_list_of_names(monkeypatch):
    """A setting added after this change cannot silently start leaking."""
    monkeypatch.setenv("AUTOSE_SOMETHING_NEW", "x")
    monkeypatch.setenv("autose_lowercase", "x")  # os.environ is case-blind on Windows
    monkeypatch.setenv("NOT_AUTOSE_OK", "kept")

    environment = child_environment()

    assert "AUTOSE_SOMETHING_NEW" not in environment
    assert not [name for name in environment if name.lower().startswith("autose_")]
    assert environment["NOT_AUTOSE_OK"] == "kept"


def test_child_environment_can_turn_off_python_s_buffering(monkeypatch):
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)

    assert "PYTHONUNBUFFERED" not in child_environment()
    unbuffered = child_environment(unbuffered=True)
    assert unbuffered["PYTHONUNBUFFERED"] == "1"
    assert _SETTING not in unbuffered
    # An unrelated variable is left exactly as it was.
    assert unbuffered.get("PATH") == os.environ.get("PATH")


def test_child_environment_is_a_copy_not_the_live_environment():
    environment = child_environment()
    environment["AUTOSE_MODEL"] = "set-in-the-copy"

    assert os.environ["AUTOSE_MODEL"] == _PARENT_VALUE


# -- R3: run_command --------------------------------------------------------


def test_run_command_does_not_pass_autose_s_settings_on(workspace, reader):
    output = run_command(reader, workspace=workspace, timeout=60)

    assert "inherited-from-autose" not in output
    assert "unset" in output
    assert "Exit code: 0" in output


# -- R4: the process manager ------------------------------------------------


def test_a_started_command_does_not_inherit_autose_s_settings(tmp_path, reader):
    manager = ProcessManager(stop_grace=0.5)
    try:
        process = manager.start(reader, cwd=tmp_path)
        assert process.wait(60), "the command did not finish"
        output = process.tail(50)
    finally:
        manager.stop_all()

    assert "unset" in output
    assert "inherited-from-autose" not in output


@pytest.mark.skipif(WINDOWS, reason="the command is written for a POSIX shell")
def test_a_started_command_is_still_unbuffered(tmp_path):
    """DR-064 survives: this change must not undo the output fix."""
    command = (
        f"{_python()} -c \"import os; "
        "print(os.environ.get('PYTHONUNBUFFERED', 'unset')); "
        "print(os.environ.get('AUTOSE_MODEL', 'unset'))\""
    )
    manager = ProcessManager(stop_grace=0.5)
    try:
        process = manager.start(command, cwd=tmp_path)
        assert process.wait(60), "the command did not finish"
        output = process.tail(50)
    finally:
        manager.stop_all()

    assert output == ["1", "unset"]


# -- R5: a watcher's command, and git --------------------------------------


@pytest.mark.skipif(WINDOWS, reason="the command is written for a POSIX shell")
def test_a_watcher_s_command_does_not_inherit_autose_s_settings(tmp_path, reader):
    result = run_watch_command(reader, root=tmp_path, timeout=60)

    assert result.exit_code == 0, result.output
    assert "unset" in result.output
    assert "inherited-from-autose" not in result.output


def test_git_and_its_hooks_do_not_inherit_autose_s_settings(tmp_path):
    """A hook git runs is a child of git, and gets git's environment."""
    if WINDOWS:
        pytest.skip("the hook is a POSIX script")
    ok, message = run_git(tmp_path, "init", "--quiet")
    assert ok, message

    seen = tmp_path / "seen.txt"
    hook = tmp_path / ".git" / "hooks" / "pre-commit"
    hook.write_text(
        f"#!{sys.executable}\n"
        "import os\n"
        f"open({str(seen)!r}, 'w').write(os.environ.get({_SETTING!r}, 'unset'))\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    assert run_git(tmp_path, "add", "a.txt")[0]
    ok, message = run_git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "one",
    )
    assert ok, message

    assert seen.read_text() == "unset"


def test_run_git_keeps_the_git_variables_it_sets(tmp_path, monkeypatch):
    """Stripping AUTOSE_* must not remove what run_git adds for git's sake."""
    from logic.common import repository

    seen: dict[str, str] = {}
    real_run = repository.subprocess.run

    def record(*args, **kwargs):
        seen.update(kwargs["env"])
        return real_run(*args, **kwargs)

    monkeypatch.setattr(repository.subprocess, "run", record)
    run_git(tmp_path, "rev-parse", "--git-dir")

    assert seen["GIT_OPTIONAL_LOCKS"] == "0"
    assert seen["GIT_PAGER"] == "cat"
    assert seen["GIT_TERMINAL_PROMPT"] == "0"
    assert _SETTING not in seen


# -- R6: the suite does not depend on the shell it is run from ------------


def test_no_other_autose_variable_reaches_a_test():
    ambient = [
        name
        for name in os.environ
        if name.upper().startswith(AUTOSE_PREFIX) and name != _SETTING
    ]
    assert ambient == []
