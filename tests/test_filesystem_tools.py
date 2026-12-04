"""Read-only filesystem tools, whole-file write, and shell confinement."""

from __future__ import annotations

import pytest

from logic.common.tools.editing import edit_file
from logic.common.tools.filesystem import (
    READ_FILE_DEFAULT_MAX_LINES,
    find_files,
    list_files,
    read_file,
    search_files,
    write_file,
)
from logic.common.tools.shell import run_command


def test_read_file_reports_range_and_total(workspace):
    (workspace.root / "m.py").write_text("a\nb\nc\n", encoding="utf-8")
    result = read_file("m.py", workspace=workspace)
    assert "m.py  (lines 1-3 of 3)" in result
    assert result.endswith("a\nb\nc")


def test_read_file_truncates_long_files_and_says_how_to_continue(workspace):
    lines = "\n".join(str(number) for number in range(500))
    (workspace.root / "big.txt").write_text(lines, encoding="utf-8")
    result = read_file("big.txt", workspace=workspace)
    assert "Truncated" in result
    assert "Continue with read_file(path='big.txt', start_line=" in result
    assert result.count("\n") <= READ_FILE_DEFAULT_MAX_LINES + 4


def test_read_file_honours_an_explicit_range(workspace):
    (workspace.root / "m.txt").write_text("1\n2\n3\n4\n", encoding="utf-8")
    result = read_file("m.txt", start_line=2, end_line=3, workspace=workspace)
    assert "2\n3" in result and "\n4" not in result


def test_read_file_errors_are_returned_not_raised(workspace):
    assert "file not found" in read_file("absent.txt", workspace=workspace)
    assert "escapes the workspace" in read_file("../x", workspace=workspace)


def test_list_files_and_find_files_skip_noise_directories(workspace):
    (workspace.root / "pkg").mkdir()
    (workspace.root / "pkg" / "mod.py").write_text("x", encoding="utf-8")
    (workspace.root / "__pycache__").mkdir()
    (workspace.root / "__pycache__" / "mod.py").write_text("x", encoding="utf-8")

    listed = list_files(".", "*.py", recursive=True, workspace=workspace)
    found = find_files("*.py", workspace=workspace)
    assert "pkg/mod.py" in listed and "__pycache__" not in listed
    assert "pkg/mod.py" in found and "__pycache__" not in found


def test_search_files_reports_path_and_line_number(workspace):
    (workspace.root / "m.py").write_text("import os\nvalue = 1\n", encoding="utf-8")
    result = search_files("value", workspace=workspace)
    assert "m.py:2: value = 1" in result


def test_search_files_searches_a_file_named_as_the_directory(workspace):
    (workspace.root / "m.py").write_text("import os\nvalue = 1\n", encoding="utf-8")
    result = search_files("value", directory="m.py", workspace=workspace)
    assert "m.py:2: value = 1" in result


def test_search_files_caps_results(workspace):
    (workspace.root / "m.txt").write_text("hit\n" * 100, encoding="utf-8")
    result = search_files("hit", max_results=5, workspace=workspace)
    assert "results capped at 5" in result


def test_search_files_reports_an_invalid_regex(workspace):
    assert "invalid pattern" in search_files("(unclosed", workspace=workspace)


def test_write_file_creates_parent_directories(workspace):
    result = write_file("deep/nested/m.py", "print(1)\n", workspace=workspace)
    assert (workspace.root / "deep" / "nested" / "m.py").read_text() == "print(1)\n"
    assert "deep/nested/m.py" in result


def test_write_file_refuses_to_escape_the_workspace(workspace):
    assert "escapes the workspace" in write_file("../x.py", "", workspace=workspace)


def test_run_command_returns_output_and_exit_code(workspace):
    result = run_command("echo hello", workspace=workspace)
    assert "hello" in result and "Exit code: 0" in result


def test_run_command_reports_a_failing_exit_code(workspace):
    assert "Exit code: 3" in run_command("exit 3", workspace=workspace)


def test_run_command_refuses_absolute_paths_parents_and_cd(workspace):
    assert "absolute path" in run_command("cat /etc/passwd", workspace=workspace)
    assert "parent path" in run_command("cat ../secret", workspace=workspace)
    assert "outside the workspace" in run_command("cd .. && ls", workspace=workspace)
    assert "outside the workspace" in run_command("cd && ls", workspace=workspace)


def test_run_command_allows_a_cd_that_stays_inside(workspace):
    (workspace.root / "sub").mkdir()
    (workspace.root / "sub" / "f.txt").write_text("hi", encoding="utf-8")
    assert "f.txt" in run_command("cd sub && ls", workspace=workspace)


@pytest.mark.parametrize(
    "command",
    [
        'python3 -c "print(10 / 2)"',
        "sed -n '/def /p' a.py",
        'grep -rn "/api" .',
        "python3 - <<'EOF'\nprint(10 / 2)\nx = '/'\nEOF",
        "git log main..HEAD",
    ],
)
def test_text_that_only_looks_like_a_path_is_not_refused(workspace, command):
    """DR-084: a path is judged by where it lands, not by a slash in the text."""
    from logic.common.tools.shell import refuse_escaping_command

    assert refuse_escaping_command(command, root=workspace.root) is None


def test_a_path_hidden_after_an_operator_or_option_is_still_found(workspace):
    assert "absolute path" in run_command("cat</etc/passwd", workspace=workspace)
    assert "absolute path" in run_command("ls --file=/etc/hosts", workspace=workspace)
    assert "parent path" in run_command("cat a/../../x", workspace=workspace)


def test_an_absolute_path_inside_the_workspace_is_allowed(workspace):
    (workspace.root / "f.txt").write_text("inside", encoding="utf-8")
    assert "inside" in run_command(f"cat {workspace.root}/f.txt", workspace=workspace)


def test_a_command_gets_no_terminal_input_and_survives_non_utf8_output(workspace):
    """DR-084: an interactive program does not wait on AutoSE's keyboard, and
    bytes that are not UTF-8 are shown rather than crashing the call."""
    (workspace.root / "b.bin").write_bytes(b"ok \xff\xfe end\n")
    assert "ok" in run_command("cat b.bin", workspace=workspace)
    assert "EOF" in run_command(
        "python3 -c \"input()\" 2>&1 || echo EOF", workspace=workspace
    )


def test_run_command_refuses_root_globs_and_double_slashes(workspace):
    assert "absolute path" in run_command("rm -rf /*", workspace=workspace)
    assert "absolute path" in run_command("rm -rf //", workspace=workspace)


def test_run_command_refuses_home_directory_references(workspace):
    assert "home directory" in run_command("cat ~/.ssh/id_rsa", workspace=workspace)
    assert "home directory" in run_command("cat $HOME/.ssh/id_rsa", workspace=workspace)
    assert "home directory" in run_command("cat ${HOME}/.ssh/id_rsa", workspace=workspace)


def test_run_command_confines_cwd_to_the_workspace(workspace):
    assert "escapes the workspace" in run_command("ls", cwd="..", workspace=workspace)


# -- build caches are not part of the project -----------------------------------
#
# A repo that has run mypy, pytest and ruff carries hundreds of hash-named
# cache files. Listed, they were the first thing a model saw of the project and
# they filled the window before anything that says what the project *is*.


def _with_caches(workspace):
    for cache, name in (
        (".mypy_cache", "cache.0.db"),
        (".pytest_cache", "nodeids"),
        (".ruff_cache", "1234567890"),
        ("__pycache__", "m.cpython-312.pyc"),
    ):
        (workspace.root / cache).mkdir()
        (workspace.root / cache / name).write_text("x", encoding="utf-8")
    (workspace.root / "src").mkdir()
    (workspace.root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (workspace.root / "README.md").write_text("# Project\n", encoding="utf-8")


def test_a_recursive_listing_leaves_out_build_caches(workspace):
    _with_caches(workspace)
    result = list_files(".", recursive=True, workspace=workspace)
    assert "src/app.py" in result and "README.md" in result
    for cache in (".mypy_cache", ".pytest_cache", ".ruff_cache", "__pycache__"):
        assert cache not in result


def test_a_flat_listing_leaves_them_out_too(workspace):
    """The non-recursive branch filtered nothing at all, which is where a
    model's *first* look at a repository usually lands."""
    _with_caches(workspace)
    result = list_files(".", workspace=workspace)
    assert "src" in result and "README.md" in result
    for cache in (".mypy_cache", ".pytest_cache", ".ruff_cache"):
        assert cache not in result


# -- one truncation notice, not two ---------------------------------------------


def test_read_file_is_bounded_by_characters_as_well_as_lines(workspace):
    """150 lines of prose is far more text than 150 lines of code.

    Unbounded on this axis, an oversized result was truncated a second time by
    `BoundedToolOutput`, and the model was handed two truncation notices naming
    two different recovery routes for one call.
    """
    (workspace.root / "wide.txt").write_text(
        "\n".join("w" * 400 for _ in range(150)), encoding="utf-8"
    )
    result = read_file("wide.txt", workspace=workspace, max_chars=2000)
    assert len(result) < 2400  # the body, plus header and notice
    assert result.count("[Truncated") == 1
    assert "start_line=" in result


def test_a_single_line_longer_than_the_whole_budget_still_returns_its_start(workspace):
    (workspace.root / "min.js").write_text("z" * 50_000, encoding="utf-8")
    result = read_file("min.js", workspace=workspace, max_chars=1000)
    assert "z" * 500 in result
    assert len(result) < 1400


def test_an_explicit_range_that_was_honoured_in_full_is_not_called_truncated(workspace):
    (workspace.root / "m.txt").write_text(
        "\n".join(str(n) for n in range(500)), encoding="utf-8"
    )
    result = read_file("m.txt", start_line=2, end_line=4, workspace=workspace)
    assert "Truncated" not in result


def test_write_file_append_adds_to_the_end(workspace):
    write_file("big.py", "a = 1\n", workspace=workspace)
    result = write_file("big.py", "b = 2\n", append=True, workspace=workspace)
    assert (workspace.root / "big.py").read_text(encoding="utf-8") == "a = 1\nb = 2\n"
    assert "2 in total" in result


# -- file names match ignoring case (DR-074) ------------------------------------
#
# A person typed "problems.md"; the file was `docs/PROBLEMS.md`. `fnmatch`
# folds case only through `os.path.normcase`, which is a no-op off Windows, so
# both name patterns below reported "No files matching" on macOS and Linux —
# on a disk that ignores case itself.


def test_find_files_ignores_case_in_an_exact_name(workspace):
    """DR-074: the name a person types is often not the name on disk."""
    (workspace.root / "docs").mkdir()
    (workspace.root / "docs" / "PROBLEMS.md").write_text("# P\n", encoding="utf-8")
    result = find_files("problems.md", workspace=workspace)
    assert "docs/PROBLEMS.md" in result


def test_find_files_ignores_case_in_a_wildcard(workspace):
    """DR-074: the wildcard half of a name is case-folded too."""
    (workspace.root / "docs").mkdir()
    (workspace.root / "docs" / "PROBLEMS.md").write_text("# P\n", encoding="utf-8")
    result = find_files("problem*", workspace=workspace)
    assert "docs/PROBLEMS.md" in result


def test_search_files_file_pattern_ignores_case(workspace):
    """DR-074: the text regex already ignored case; the file_pattern did not."""
    (workspace.root / "app.py").write_text("value = 1\n", encoding="utf-8")
    result = search_files("value", file_pattern="*.PY", workspace=workspace)
    assert "app.py:1: value = 1" in result


def test_find_files_still_finds_what_an_exact_match_found(workspace):
    """DR-074: folding case only adds matches; it never loses an exact one.

    `[!a-z]*` asks for a name not starting with a lowercase letter, and `ß`
    folds to the two letters `ss`, so folding alone lost both of these.
    """
    (workspace.root / "Foo.py").write_text("", encoding="utf-8")
    (workspace.root / "ß.txt").write_text("", encoding="utf-8")
    assert "Foo.py" in find_files("[!a-z]*", workspace=workspace)
    assert "ß.txt" in find_files("?.txt", workspace=workspace)


# -- a Python file that no longer parses is reported (DR-085) ------------------


def test_writing_python_that_does_not_parse_says_so(workspace):
    result = write_file("agent.py", "def answer(:\n    pass\n", workspace=workspace)
    assert result.startswith("Wrote 2 line(s)")
    assert "no longer parses as Python" in result and "line 1" in result
    assert (workspace.root / "agent.py").read_text() == "def answer(:\n    pass\n"


def test_an_edit_that_breaks_python_says_so(workspace):
    (workspace.root / "agent.py").write_text("x = f(1)\n", encoding="utf-8")
    result = edit_file(
        "agent.py", edits=[{"old_str": "f(1)", "new_str": "f(1))"}], workspace=workspace
    )
    assert result.startswith("Edited 1 block(s)")
    assert "unmatched ')'" in result


def test_valid_python_and_other_files_get_no_warning(workspace):
    assert "parses" not in write_file("ok.py", "x = 1\n", workspace=workspace)
    assert "parses" not in write_file("notes.txt", "def (:\n", workspace=workspace)
    assert "parses" not in write_file("esc.py", 'p = "\\d"\n', workspace=workspace)


def test_an_append_in_parts_is_not_checked(workspace):
    write_file("big.py", "def f():\n", workspace=workspace)
    result = write_file("big.py", "    return (1,\n", append=True, workspace=workspace)
    assert "parses" not in result


def test_edits_sent_as_json_text_are_applied(workspace):
    (workspace.root / "a.py").write_text("x = 1\n", encoding="utf-8")
    result = edit_file(
        "a.py", edits='[{"old_str": "x = 1", "new_str": "x = 2"}]', workspace=workspace
    )
    assert result.startswith("Edited 1 block(s)")
    assert (workspace.root / "a.py").read_text() == "x = 2\n"
    one = edit_file(
        "a.py", edits='{"old_str": "x = 2", "new_str": "x = 3"}', workspace=workspace
    )
    assert one.startswith("Edited 1 block(s)")


def test_edits_that_are_plain_text_are_still_refused(workspace):
    (workspace.root / "a.py").write_text("x = 1\n", encoding="utf-8")
    assert "must be an array" in edit_file("a.py", edits="x = 2", workspace=workspace)
    broken = edit_file("a.py", edits="[not json", workspace=workspace)
    assert "not a JSON array" in broken and "at character 1" in broken


def test_edits_as_broken_json_say_where_it_breaks(workspace):
    """A regex with an unescaped quote broke the 4B's JSON text (DR-085)."""
    (workspace.root / "a.py").write_text("x = 1\n", encoding="utf-8")
    text = '[{"old_str": "x = 1", "new_str": "p = r"\\d+""}]'
    result = edit_file("a.py", edits=text, workspace=workspace)
    assert result.startswith("Error: 'edits' was sent as text")
    assert 'right after \'[{"old_str": "x = 1", "new_str": "p = r"\'' in result
    assert (workspace.root / "a.py").read_text() == "x = 1\n"


# -- invisible characters (DR-085) ---------------------------------------------------


def test_read_file_names_invisible_characters(workspace):
    from logic.common.tools.filesystem import read_file

    (workspace.root / "chat.txt").write_text(
        "plain line\n[26/10/26, 8:01:15 AM] Sec A: ‎Varun joined\n", encoding="utf-8"
    )
    shown = read_file("chat.txt", workspace=workspace)
    assert "U+200E left-to-right mark (1x)" in shown
    assert "line 2" in shown and "' AM] Sec A: '" in shown
    assert "\\u200e?" in shown


def test_read_file_without_invisible_characters_has_no_note(workspace):
    from logic.common.tools.filesystem import read_file

    (workspace.root / "a.txt").write_text("café \U0001f525 ok\n", encoding="utf-8")
    assert "Note:" not in read_file("a.txt", workspace=workspace)


def test_a_read_from_the_middle_points_at_the_file_line(workspace):
    from logic.common.tools.filesystem import read_file

    (workspace.root / "a.txt").write_text("a\nb\nc d\n", encoding="utf-8")
    assert "line 3" in read_file("a.txt", start_line=2, workspace=workspace)


def test_an_edit_that_renames_a_function_adds_no_warning(workspace):
    """A warning about the old name made the 4B add it back as an alias,
    failing a rename task; it was removed (DR-085)."""
    (workspace.root / "users.py").write_text("def getUsr(uid):\n    return uid\n", encoding="utf-8")
    result = edit_file(
        "users.py", [{"old_str": "def getUsr(", "new_str": "def get_user("}], workspace=workspace
    )
    assert result.startswith("Edited 1 block(s)") and "Warning" not in result


def test_edits_as_json_text_with_a_stray_closing_brace(workspace):
    (workspace.root / "a.py").write_text("x = 1\n", encoding="utf-8")
    sent = '[{"old_str": "x = 1", "new_str": "x = 2"}]}'
    assert edit_file("a.py", sent, workspace=workspace).startswith("Edited 1 block")


def test_edits_as_json_text_with_trailing_words_are_still_refused(workspace):
    (workspace.root / "a.py").write_text("x = 1\n", encoding="utf-8")
    sent = '[{"old_str": "x = 1", "new_str": "x = 2"}] and more'
    assert edit_file("a.py", sent, workspace=workspace).startswith("Error")


# -- not found, with what was meant (DR-085) ------------------------------------------


def test_a_missing_package_path_names_the_module(workspace):
    from logic.common.tools.filesystem import read_file

    (workspace.root / "harness").mkdir()
    (workspace.root / "harness" / "llm.py").write_text("def chat(): ...\n", encoding="utf-8")
    result = read_file("harness/llm/chat.py", workspace=workspace)
    assert result == "Error: file not found: harness/llm/chat.py. Did you mean harness/llm.py?"


def test_a_missing_path_names_files_of_the_same_name(workspace):
    from logic.common.tools.filesystem import list_files, read_file

    (workspace.root / "agent.py").write_text("x = 1\n", encoding="utf-8")
    (workspace.root / "tests").mkdir()
    assert read_file("fab/agent.py", workspace=workspace).endswith("Did you mean agent.py?")
    assert edit_file("fab/agent.py", edits=[{"old_str": "x", "new_str": "y"}], workspace=workspace).endswith(
        "Did you mean agent.py?"
    )
    assert list_files("ws/tests", workspace=workspace).endswith("Did you mean tests?")


def test_a_missing_path_with_nothing_near_is_plain(workspace):
    from logic.common.tools.filesystem import read_file

    assert read_file("data/energy_model.json", workspace=workspace) == (
        "Error: file not found: data/energy_model.json"
    )
