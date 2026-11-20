# DR-073: The Commands AutoSE Runs Do Not Inherit AutoSE's Own Settings

- **Status:** Accepted
- **Date:** 2026-11-15
- **Decision owners:** AutoSE maintainers
- **Scope:** a new `src/logic/common/environment.py` (`child_environment`), and its use at every place AutoSE starts a child that does work: `run_command` in `src/logic/common/tools/shell.py`, `_unbuffered_environment` and so both `BackgroundProcess.launch` call sites in `src/logic/common/processes.py`, `run_watch_command` in `src/logic/automation.py`, and `run_git` in `src/logic/common/repository.py`. The test suite's isolation is part of the decision: the autouse fixture in `tests/conftest.py`. Fixes `docs/PROBLEMS.md` P7. DR-064's `PYTHONUNBUFFERED=1` is unchanged.

## Context

**The observation.** `autose-go` starts AutoSE with `AUTOSE_PROVIDER`, `AUTOSE_BASE_URL`, `AUTOSE_MODEL` and `AUTOSE_CONTEXT_LIMIT` exported. In one run (`docs/PROBLEMS.md` P5–P9), AutoSE's own full test run reported three failures — `test_gui.py::test_a_window_can_be_made_the_default_for_the_workspace`, `test_gui.py::test_two_saves_at_once_leave_the_file_and_the_default_agreeing`, and `test_providers.py::test_the_configured_provider_gets_its_stored_key`. Validate and Execute both counted them against the change under review, and Execute spent a turn on `git stash` checking whether they were pre-existing.

They had nothing to do with the change. Reproduced in a shell that exports those four variables:

```
$ uv run pytest tests/test_gui.py -q
2 failed, 128 passed        # assert 128000 == 65536 in load_config(workspace_root=tmp_path)
$ uv run pytest tests/test_providers.py -k configured_provider_gets_its_stored_key -q
assert '' == 'sk-ollama-0123456789abcdef'
$ env -u AUTOSE_CONTEXT_LIMIT -u AUTOSE_PROVIDER -u AUTOSE_BASE_URL -u AUTOSE_MODEL \
    uv run pytest tests/test_gui.py tests/test_providers.py -q
130 passed
```

**Why.** `run_command` started a child with no `env=`, so the child inherited AutoSE's whole environment. The child there was `pytest`, running *this* repository's suite; that suite has tests that call `load_config` and tests that resolve a provider key, and both read the same variables, because they read the same process environment. AutoSE's launch shell had become the test suite's configuration.

**The general problem, not just the tests.** Any command AutoSE runs — a project's test suite, a build, a lint, a script the model wrote, a watcher the user defined, a git hook — is a program with its own configuration, started from an environment that was meant for a different program. The failure is quiet and unpredictable: it only shows if the child happens to read a variable with the same name. And it goes the other way too: `AUTOSE_API_KEY` reaching a child is a key handed to a program nobody vetted.

The variables involved are the seven in `src/logic/config.py`: `AUTOSE_BASE_URL`, `AUTOSE_API_KEY`, `AUTOSE_MODEL`, `AUTOSE_PROVIDER`, `AUTOSE_CONTEXT_LIMIT`, `AUTOSE_WORKSPACE`, `AUTOSE_CONFIG`.

## Decision

**Every child AutoSE starts gets this process's environment with the `AUTOSE_` prefix removed.** One function does it:

```python
# src/logic/common/environment.py
def child_environment(*, unbuffered: bool = False) -> dict[str, str]:
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(AUTOSE_PREFIX)
    }
    if unbuffered:
        environment["PYTHONUNBUFFERED"] = "1"
    return environment
```

**The rule is the prefix, not the list of names.** A list would be correct today and wrong the first time a name is added to `config.py`, and it would have to be kept in step with that file forever. The prefix cannot fall out of step. It is matched against the *uppercase* form of each name because `os.environ` is case-insensitive on Windows, where `autose_model` and `AUTOSE_MODEL` are the same variable.

**Every site, no exceptions.** Four places in `src/` start a child that does work:

| Site | What it runs |
|---|---|
| `run_command` → `subprocess.run` (`tools/shell.py`) | whatever the model or a person asks for: tests, builds, scripts |
| `BackgroundProcess.launch` → `subprocess.Popen` (`processes.py`), which serves `ProcessManager.start`, `run_command`'s `&` form and the Terminals panel | servers, watchers, anything that keeps running |
| `run_watch_command` (`automation.py`) | a probe command the user wrote into a watcher |
| `run_git` (`repository.py`) | git, and any hook git runs |

`_unbuffered_environment()` keeps its name and becomes `child_environment(unbuffered=True)`, so both `launch` call sites inherit the fix and DR-064's promise (a Python server's first line arrives when it is printed) still holds — a stripped `AUTOSE_MODEL` does not imply a buffered stdout.

`run_git` keeps `GIT_OPTIONAL_LOCKS=0`, `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0`, set on top of the stripped copy. These are environment variables for the child, which is what their stripping treats git's own `GIT_*` namespace as untouched.

**Nothing else is stripped.** `PATH`, `HOME`, a virtualenv's activation, `CI`, each provider's own key file, `GIT_*`, `PYTHON*` — all inherited as before. Only AutoSE's own namespace is removed, so a command's behaviour in every other respect is exactly what it was.

**The test suite stops depending on the shell it was launched from.** `tests/conftest.py` gains an autouse fixture that deletes every `AUTOSE_*` name at the start of each test:

```python
@pytest.fixture(autouse=True)
def no_ambient_autose_settings(monkeypatch):
    for name in list(os.environ):
        if name.upper().startswith(AUTOSE_PREFIX):
            monkeypatch.delenv(name, raising=False)
```

This is the second half of the fix and it is not redundant with the first. Stripping at `run_command` fixes the child AutoSE starts; the fixture makes the suite honest when a developer runs `uv run pytest` from a shell that launched AutoSE, which is exactly the situation the three failures appeared in. It also means a test that wants a setting sets it itself (`tests/test_headless.py`, `tests/test_config.py`) and is not fighting the shell. `tests/test_config.py`'s own `_no_ambient_config` fixture keeps its fixed list; the list is now redundant, and the fixture still handles `XDG_CONFIG_HOME` and the working directory.

`tests/test_environment.py` covers each site with one test: a child prints `os.environ.get('AUTOSE_MODEL', 'unset')` while the parent has it set, and the test asserts `unset`. Each of those tests fails if its call site passes no `env=`, which is the property the change exists for.

## Consequences

### Positive

- AutoSE can run a project's test suite, build or watcher without its own configuration leaking in, so "this looked red when AutoSE reported it but passes here" stops happening for this cause.
- A model-issued command, or a watcher command that arrived in a repository, does not receive `AUTOSE_API_KEY`.
- The suite is the same suite whatever shell runs it, which is what makes a red result mean something to then Validate, Execute and a person reading either.
- One function, one place to change; a future `AUTOSE_*` setting is covered the moment it is named.

### Negative

- A child that *deliberately* wanted one of these variables — a script invoking `autose` itself and expecting the same provider — no longer gets it and must be passed it explicitly. No such case exists in this repository; if one appears it should set the variable in its own command or config file.
- The strip is one more thing that can confuse somebody debugging a child by hand: the environment in AutoSE's terminal is not the one the child saw. `docs/PROBLEMS.md` and this record are the record of why.
- The `AUTOSE_` prefix is now a reserved namespace, not just a naming convention: any variable a child needs must not be called `AUTOSE_…`.
- One `subprocess` site, the Windows `taskkill` in `processes.py`, passes no `env=` and inherits. It is AutoSE's own housekeeping with no model input and no output to read, and stripping there would be a change with no observable effect.

## Alternatives considered

- **An enumerated list of the seven names from `config.py`.** Precise about what it removes, and wrong the first time a name is added — a leak that is invisible until it causes a confusing failure, which is the failure mode this record exists to end. Rejected for that reason, not for brevity: the prefix rule removes exactly one class of name and no more.
- **An opt-out — a config flag or an environment variable that keeps the inheritance.** P7's own wording allows one ("unless the person asks otherwise"), and it was considered seriously. It loses on cost and on what it protects: no caller in this repository wants the inheritance, a knob that only turns a bug back on has one setting, and a child that genuinely needs a setting can be given it explicitly. A knob added later is a reversible change; an unrequested one is a second code path and a second test matrix.
- **Fix only the tests (the conftest fixture alone).** Reproduces the green suite, and fixes nothing about AutoSE running a user's tests, a build or a watcher. It is kept *in addition*, because it also covers a person running pytest by hand from an AutoSE shell — where no `run_command` is involved at all.
- **Strip only for `run_command`.** The narrowest fix for the observed symptom, and it leaves `ProcessManager`, watchers and git-with-hooks inheriting. The four sites are the same defect, and the helper is the same size either way.
- **Pass `env=` nowhere and instead document "unset these before running AutoSE".** Puts the P7 workaround in every launch script, and reverses it only for the launch that remembered. This is what the run that found the problem was already doing with `AUTOSE_CONTEXT_LIMIT` — a workaround for a different problem that then caused this one.
