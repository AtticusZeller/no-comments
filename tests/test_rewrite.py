import os
import subprocess
import sys
from pathlib import Path

import pytest

from no_comments.cli import main


def prepare(capsys, *rows):
    assert main(["audit"]) == 0
    Path("audit.txt").write_text(capsys.readouterr().out, encoding="utf-8")
    Path("review.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")


def run():
    return main(["strip", "review.txt", "--audit", "audit.txt"])


def test_strip_python_comments_by_segment(repo, capsys):
    path = repo.write(
        "a.py",
        "# obsolete\n# external limit\n\n"
        "é = 1  # obsolete inline  # constraint  # investigate   \n"
        "y = 2  # noqa  # obsolete last   \n"
        "z = 3  # encode\n",
    )
    repo.commit()
    prepare(
        capsys,
        "a.py:4:41 | WORKAROUND | investigate | evidence | -",
        "a.py:1:1 | DELETE | redundant | - | -",
        "a.py:4:8 | DELETE | redundant | - | -",
        "a.py:2:1 | KEEP | external | docs | # KEEP: external limit",
        "a.py:4:27 | KEEP | external | docs | # KEEP: external | constraint",
        "a.py:5:16 | DELETE | redundant | - | -",
        "a.py:6:8 | ENCODE | constraint | evidence | -",
    )
    assert run() == 0, capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == (
        "\n# KEEP: external limit\n# KEEP: external | constraint\n"
        "é = 1  # investigate\ny = 2  # noqa\nz = 3  # encode\n"
    )
    assert main(["verify-strip"]) == 0
    assert main(["audit", "a.py"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "a.py:4:8: NC001 comment not allowed: # investigate",
        "a.py:6:8: NC001 comment not allowed: # encode",
    ]


def test_strip_docstrings_uses_syntax_spans_and_keeps_empty_suites_valid(repo, capsys):
    path = repo.write(
        "a.py",
        '"""Old module.\nMore text.\n"""\n\n'
        'async def f():\n    """Only statement."""\n\n'
        'class A: "Only statement."\n\n'
        'def g():\n    """Old guidance.\n    More text.\n    """\n    return 3\n\n'
        'if True: "obsolete"; x = 2\n',
    )
    repo.commit()
    prepare(
        capsys,
        "a.py:1:1 | DELETE | redundant | - | -",
        "a.py:6:5 | DELETE | redundant | - | -",
        "a.py:8:10 | DELETE | redundant | - | -",
        'a.py:11:5 | KEEP | external | docs | # KEEP: uses "quotes" and \\slashes',
        "a.py:16:10 | DELETE | redundant | - | -",
    )
    assert run() == 0, capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == (
        "\nasync def f():\n    ...\n\nclass A: ...\n\n"
        'def g():\n    """KEEP: uses \\"quotes\\" and \\\\slashes"""\n    return 3\n\n'
        "if True: x = 2\n"
    )
    assert main(["verify-strip"]) == 0


def test_strip_shell_uses_comment_nodes_and_preserves_crlf_and_bom(repo, capsys):
    path = repo.write("a.sh", "")
    path.write_bytes(
        b"\xef\xbb\xbf#!/bin/bash\r\n# untouched\r\n# obsolete\n"
        b'  printf "%s" "# literal"  # constraint  # obsolete\n'
        b"cat <<EOF\n# heredoc\nEOF\n"
    )
    repo.commit()
    prepare(
        capsys,
        "a.sh:3:1 | DELETE | redundant | - | -",
        "a.sh:4:28 | KEEP | external | docs | # KEEP: external constraint",
        "a.sh:4:42 | DELETE | redundant | - | -",
    )
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == (
        b"\xef\xbb\xbf#!/bin/bash\r\n# untouched\r\n  # KEEP: external constraint\n"
        b'  printf "%s" "# literal"\ncat <<EOF\n# heredoc\nEOF\n'
    )
    assert main(["verify-strip"]) == 0


@pytest.mark.parametrize("replacement", ["value = 1\n", "# changed\n"])
def test_strip_does_not_write_any_file_when_one_location_is_stale(repo, capsys, replacement):
    first = repo.write("first.py", "# original\n")
    last = repo.write("last.py", "# original\n")
    repo.commit()
    prepare(
        capsys,
        "first.py:1:1 | DELETE | redundant | - | -",
        "last.py:1:1 | ENCODE | constraint | evidence | -",
    )
    last.write_text(replacement, encoding="utf-8")
    assert run() == 2
    assert "last.py:1:1: does not match the saved audit output" in capsys.readouterr().err
    assert first.read_text(encoding="utf-8") == "# original\n"
    assert last.read_text(encoding="utf-8") == replacement


def test_strip_compares_exactly_the_displayed_prefix(repo, capsys):
    prefix = "# " + "界" * 58
    path = repo.write("a.py", prefix + " old tail\n")
    repo.commit()
    prepare(capsys, "a.py:1:1 | DELETE | redundant | - | -")
    path.write_text(prefix + " new tail\n", encoding="utf-8")
    assert run() == 0
    assert not path.read_bytes()


def execute(*command):
    result = subprocess.run(command, check=True, capture_output=True)
    assert not result.stderr
    return result.stdout


def test_shell_strip_refuses_crlf_comment_removal(repo, capsys):
    path = repo.write("a.sh", "")
    command = b'printf "<%s>\\n" foo'
    tail = b'printf "next\\n"\n'
    source = command + b"\t# stale\r\n" + tail
    path.write_bytes(source)
    repo.commit()
    before = execute("bash", "a.sh")
    prepare(capsys, "a.sh:1:21 | DELETE | redundant | - | -")
    assert run() == 2
    assert "CRLF" in capsys.readouterr().err
    assert path.read_bytes() == source
    assert execute("bash", "a.sh") == before == b"<foo>\nnext\n"
    path.write_bytes(command + b"\r\n" + tail)
    assert execute("bash", "a.sh") == b"<foo\r>\nnext\n"
    assert main(["verify-strip"]) == 1
    path.write_bytes(command + b"\n" + tail)
    assert main(["verify-strip"]) == 1


HEREDOC_NBSP_BODY = b"# Title\xc2\xa0# Subtitle  #Tag\n"


@pytest.mark.parametrize(
    ("source", "location", "deferred_nbsp_segment"),
    [
        (b'printf "<%s>\\n" foo\r# stale\r\n', "1:21", False),
        (b'printf "<%s>\\n" foo\\\n# stale\r\n', "2:1", False),
        (b'printf "<%s>\\n" foo\\\n# stale\n', "2:1", False),
        (b'printf "<%s>\\n" foo\\ \\\n# stale\n', "2:1", False),
        (b'printf "<%s>\\n" $(printf foo)\\\n# stale\n', "2:1", False),
        (b'shopt -s extglob\nprintf "<%s>\\n" @(a|b)# stale\r\n', "2:23", False),
        (b'shopt -s extglob\nprintf "<%s>\\n" foo\r# @(a|b)# stale\r\n', "2:21", False),
        (b'shopt -s extglob\nprintf "<%s>\\n" @(a|b)#"one\n# literal\ntwo"\n', "3:1", False),
        (b"shopt -s extglob\nprintf '<%s>\\n' @(a|b)#'one\n# literal\ntwo'\n", "3:1", False),
        (b"cat <<EOF\nEOF\r\nfoo\r # literal\nEOF\n", "3:6", False),
        (b"cat <<EOF\nEOF\r\n# literal\nEOF\n", "3:1", False),
        (b"cat <<EOF\n EOF\n# literal\nEOF\n", "3:1", False),
        (b"cat <<EOF\nEOF \n# literal\nEOF\n", "3:1", False),
        (b"cat <<EOF\nleft\\\nEOF\n# literal\nEOF\n", "4:1", False),
        (
            b"cat /dev/fd/3 /dev/fd/4 3<<'HEADER' 4<<'BODY'\nheader\nHEADER\n"
            + HEREDOC_NBSP_BODY + b"BODY\n",
            "4:9",
            True,
        ),
        (b"<<'EOF' cat\n" + HEREDOC_NBSP_BODY + b"EOF\n", "2:9", True),
        (
            b"3<<'HEADER' 4<<'BODY' cat /dev/fd/3 /dev/fd/4\nheader\nHEADER\n"
            + HEREDOC_NBSP_BODY + b"BODY\n",
            "4:9",
            True,
        ),
        (b"printf '<%s>\\n' \"`printf '[%s]' foo\r\\\\ # literal\n`\"\n", "1:40", False),
        (b"printf '<%s>\\n' \"`printf '[%s]' foo\\\\ # literal\n`\"\n", "1:39", False),
        (b"printf '<%s>\\n' `printf '[%s]' foo\\\\ # literal\n`\n", "1:38", False),
    ],
    ids=[
        "cr-before-hash",
        "continued-word-crlf",
        "continued-word-lf",
        "escaped-blank",
        "continued-substitution",
        "extglob",
        "extglob-with-cr",
        "multiline-double-quote",
        "multiline-single-quote",
        "heredoc-inline-cr",
        "heredoc-cr-terminator",
        "heredoc-leading-space",
        "heredoc-trailing-space",
        "heredoc-continued-terminator",
        "multiple-heredocs",
        "leading-heredoc",
        "multiple-leading-heredocs",
        "backticks-with-cr",
        "quoted-backticks",
        "bare-backticks",
    ],
)
def test_shell_strip_preserves_behavior_at_ambiguous_comment_boundaries(
    repo, capsys, source, location, deferred_nbsp_segment
):
    path = repo.write("a.sh", "")
    path.write_bytes(source)
    repo.commit()
    before = execute("bash", "a.sh")
    prepare(capsys, f"a.sh:{location} | DELETE | redundant | - | -")
    assert f"a.sh:{location}: NC001" in Path("audit.txt").read_text()
    status = run()
    if status != 0:
        assert status == 2
        assert path.read_bytes() == source
    assert execute("bash", "a.sh") == before
    if status == 0:
        assert main(["verify-strip"]) == 0
    if deferred_nbsp_segment:
        assert status == 2
        assert "rewritten comments do not match the review" in capsys.readouterr().err
        return

    row, col = map(int, location.split(":"))
    lines = source.split(b"\n")
    lines[row - 1] = lines[row - 1][: col - 1]
    path.write_bytes(b"\n".join(lines))
    assert execute("bash", "a.sh") != before
    assert main(["verify-strip"]) != 0


@pytest.mark.parametrize("space", [b" ", b"\t"], ids=["space", "tab"])
def test_shell_strip_and_verify_preserve_escaped_whitespace(repo, capsys, space):
    path = repo.write("a.sh", "")
    prefix = b'printf "<%s>\\n" foo\\'
    next_line = b'\nprintf "next\\n"\n'
    source = prefix + space + b"  # stale" + next_line
    path.write_bytes(source)
    repo.commit()
    before = execute("bash", "a.sh")
    assert before == b"<foo" + space + b">\nnext\n"
    col = source.index(b"#") + 1
    prepare(capsys, f"a.sh:1:{col} | DELETE | redundant | - | -")
    assert run() == 0
    assert path.read_bytes() == prefix + space + next_line
    assert execute("bash", "a.sh") == before
    assert main(["verify-strip"]) == 0
    path.write_bytes(prefix + next_line)
    assert execute("bash", "a.sh") != before
    assert main(["verify-strip"]) == 1
    assert "a.sh: code changed" in capsys.readouterr().out


def test_strip_keeps_newline_that_ends_a_shell_continuation(repo, capsys):
    path = repo.write("a.sh", "")
    prefix = b'printf "%s\\n" first \\\n'
    next_command = b'printf "next\\n"\n'
    path.write_bytes(prefix + b"# stale\n" + next_command)
    repo.commit()
    before = execute("bash", "a.sh")
    prepare(capsys, "a.sh:2:1 | DELETE | redundant | - | -")
    assert run() == 0
    assert path.read_bytes() == prefix + b"\n" + next_command
    assert execute("bash", "a.sh") == before == b"first\nnext\n"
    assert main(["verify-strip"]) == 0
    path.write_bytes(prefix + next_command)
    assert execute("bash", "a.sh") != before
    assert main(["verify-strip"]) == 1


@pytest.mark.parametrize(
    ("source", "rows", "unsafe", "verify_exit"),
    [
        (
            '# stale\n# stale again\n# coding: latin-1\nprint("é")\n',
            ("1:1 | DELETE | redundant | - | -", "2:1 | DELETE | redundant | - | -"),
            '# coding: latin-1\nprint("é")\n',
            2,
        ),
        (
            'print("é") # stale\n',
            ("1:12 | KEEP | external | docs | # KEEP: reference coding: latin-1",),
            '# KEEP: reference coding: latin-1\nprint("é")\n',
            2,
        ),
        (
            '# stale\n# reminder\n# coding: utf-8\nprint("é")\n',
            ("1:1 | DELETE | redundant | - | -",),
            '# reminder\n# coding: utf-8\nprint("é")\n',
            1,
        ),
        (
            '# stale\r# stale again\r# coding: latin-1\rprint("é")\r',
            ("1:1 | DELETE | redundant | - | -", "2:1 | DELETE | redundant | - | -"),
            '# coding: latin-1\rprint("é")\r',
            2,
        ),
    ],
    ids=["moved-cookie", "inserted-cookie", "same-codec-new-cookie", "bare-cr"],
)
def test_strip_rejects_effective_python_encoding_changes(
    repo, capsys, source, rows, unsafe, verify_exit
):
    earlier = repo.write("first.py", "# stale\nprint(1)\n")
    path = repo.write("a.py", source)
    repo.commit()
    before = execute(sys.executable, "a.py")
    prepare(capsys, "first.py:1:1 | DELETE | redundant | - | -", *(f"a.py:{r}" for r in rows))
    assert run() == 2
    assert "effective Python encoding declaration changed" in capsys.readouterr().err
    assert earlier.read_bytes() == b"# stale\nprint(1)\n"
    assert path.read_bytes() == source.encode()
    assert execute(sys.executable, "a.py") == before == "é\n".encode()
    path.write_bytes(unsafe.encode())
    assert main(["verify-strip"]) == verify_exit
    captured = capsys.readouterr()
    if verify_exit == 2:
        assert "unsupported Python encoding 'iso8859-1'" in captured.err
    else:
        assert "a.py: code changed" in captured.out


@pytest.mark.parametrize("name", ["a.sh", "a.py"])
def test_strip_rejects_activated_or_lost_shebang(repo, capsys, name):
    code = b'printf "ok\\n"\n' if name.endswith(".sh") else b'print("ok")\n'
    path = repo.write(name, "")
    source = b"# stale\n#!/bin/false\n" + code
    path.write_bytes(source)
    path.chmod(0o755)
    repo.commit()
    before = (
        execute("bash", "-c", "./a.sh") if name.endswith(".sh") else execute(sys.executable, name)
    )
    prepare(capsys, f"{name}:1:1 | DELETE | redundant | - | -")
    assert run() == 2
    assert "effective shebang changed" in capsys.readouterr().err
    assert path.read_bytes() == source
    after = (
        execute("bash", "-c", "./a.sh") if name.endswith(".sh") else execute(sys.executable, name)
    )
    assert after == before == b"ok\n"
    path.write_bytes(source.partition(b"\n")[2])
    assert main(["verify-strip"]) == 1
    if name.endswith(".sh"):
        failed = subprocess.run(["./a.sh"], check=False, capture_output=True)
        assert (failed.returncode, failed.stdout) == (1, b"")
    repo.commit()
    path.write_bytes(source)
    assert main(["verify-strip"]) == 1


def test_strip_preserves_python_shebang_encoding_crlf_and_tabs(repo, capsys):
    path = repo.write("a.py", "")
    header = b"#!/usr/bin/env python3\r\n# coding: utf-8\r\ndef f():\r\n"
    body = '\tx = "é"  # stale\r\n\treturn x\r\nprint(f())\r\n'.encode()
    path.write_bytes(header + body)
    repo.commit()
    before = execute(sys.executable, "a.py")
    prepare(capsys, "a.py:4:11 | KEEP | external | docs | # KEEP: external constraint")
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == header + b"\t# KEEP: external constraint\r\n" + body.replace(
        b"  # stale", b""
    )
    assert execute(sys.executable, "a.py") == before
    assert main(["verify-strip"]) == 0


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges on Windows")
@pytest.mark.parametrize("link_type", ["file", "parent"])
def test_audit_skips_symlinks_and_strip_rejects_them(repo, tmp_path, capsys, link_type):
    original = b"# stale\nvalue = 1\n"
    target = tmp_path / "external.py"
    target.write_bytes(original)
    first = repo.write("first.py", "# stale\n")
    if link_type == "file":
        name = "link.py"
        Path(name).symlink_to(target)
    else:
        name = "link/external.py"
        Path("link").symlink_to(tmp_path, target_is_directory=True)
    repo.commit()
    prepare(
        capsys,
        "first.py:1:1 | DELETE | redundant | - | -",
        f"{name}:1:1 | DELETE | redundant | - | -",
    )
    saved = Path("audit.txt").read_text()
    assert saved == "first.py:1:1: NC001 comment not allowed: # stale\n"
    assert main(["audit", name]) == 0
    assert not capsys.readouterr().out
    Path("audit.txt").write_text(saved + f"{name}:1:1: NC001 comment not allowed: # stale\n")
    assert run() == 2
    assert f"{name}:1:1: symbolic links are not supported" in capsys.readouterr().err
    assert first.read_bytes() == b"# stale\n"
    assert target.read_bytes() == original
    assert repo.git("diff", "--name-only") == ""


@pytest.mark.parametrize(
    ("decision", "suggestion", "preserved"),
    [
        ("DELETE", "-", b""),
        ("KEEP", "# KEEP: external constraint", b"    # KEEP: external constraint\n"),
        ("ENCODE", "-", b"    # constraint\n"),
    ],
)
def test_strip_combines_docstring_and_nested_comment_edits(
    repo, capsys, decision, suggestion, preserved
):
    path = repo.write("a.py", "")
    header = b"def f():\n"
    code = b"    return 1\nprint(f())\n"
    path.write_bytes(header + b'    (\n        "old"  # constraint\n    )\n' + code)
    repo.commit()
    before = execute(sys.executable, "a.py")
    prepare(
        capsys,
        "a.py:2:5 | DELETE | redundant | - | -",
        f"a.py:3:16 | {decision} | external | docs | {suggestion}",
    )
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == header + preserved + code
    assert execute(sys.executable, "a.py") == before
    assert main(["verify-strip"]) == 0


@pytest.mark.parametrize(
    ("name", "command", "source", "location", "rewritten"),
    [
        (
            "a.py",
            sys.executable,
            b'def f():\n    x = """literal\n# inside string\n"""  # stale\n    return x\nprint(f())\n',
            "4:6",
            b'def f():\n    # KEEP: external constraint\n    x = """literal\n# inside string\n"""\n    return x\nprint(f())\n',
        ),
        (
            "a.sh",
            "bash",
            b'printf "%s\\n" "one\ntwo"  # stale\n',
            "2:7",
            b'# KEEP: external constraint\nprintf "%s\\n" "one\ntwo"\n',
        ),
        (
            "a.sh",
            "bash",
            b"cat \\\n <<EOF # stale\nbody\nEOF\n",
            "2:8",
            b"# KEEP: external constraint\ncat \\\n <<EOF\nbody\nEOF\n",
        ),
    ],
    ids=["python-string", "shell-string", "shell-heredoc"],
)
def test_strip_places_keep_above_multiline_statement(
    repo, capsys, name, command, source, location, rewritten
):
    path = repo.write(name, "")
    path.write_bytes(source)
    repo.commit()
    before = execute(command, name)
    prepare(capsys, f"{name}:{location} | KEEP | external | docs | # KEEP: external constraint")
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == rewritten
    assert execute(command, name) == before
    assert main(["verify-strip"]) == 0


def test_strip_reports_paths_written_before_io_failure(repo, capsys, monkeypatch):
    first = repo.write("first.py", "# stale\nx = 1\n")
    last = repo.write("last.py", "# stale\nx = 2\n")
    repo.commit()
    prepare(
        capsys,
        "first.py:1:1 | DELETE | redundant | - | -",
        "last.py:1:1 | DELETE | redundant | - | -",
    )
    original_write = Path.write_bytes

    def write(path, data):
        if path == last:
            raise PermissionError("permission denied")
        return original_write(path, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    assert run() == 2
    assert (
        f"could not write {last}: permission denied; already written: {first}"
        in capsys.readouterr().err
    )
    assert first.read_bytes() == b"x = 1\n"
    assert last.read_bytes() == b"# stale\nx = 2\n"


def test_strip_rejects_keep_suggestion_with_multiple_comment_segments(repo, capsys):
    path = repo.write("a.py", "x = 1  # stale\n")
    repo.commit()
    prepare(capsys, "a.py:1:8 | KEEP | external | docs | # KEEP: literal # x")
    assert run() == 2
    assert "a.py:1:8: KEEP suggestion must be a single comment segment" in capsys.readouterr().err
    assert path.read_bytes() == b"x = 1  # stale\n"


@pytest.mark.parametrize("newline", [b"\n", b"\r"], ids=["lf", "bare-cr"])
def test_non_utf8_python_is_never_audited_rewritten_or_verified(repo, capsys, newline):
    header = b"# coding: unicode_escape" + newline
    code = b'print("before")  # stale \\u000aprint("after")' + newline
    source = header + code
    path = repo.write("a.py", "")
    path.write_bytes(source)
    repo.commit()
    before = execute(sys.executable, "a.py")
    assert main(["audit"]) == 0
    capture = capsys.readouterr()
    message = "unsupported Python encoding 'unicode-escape'; expected UTF-8"
    assert message in capture.err
    assert capture.out == ""
    Path("review.txt").write_text("a.py:2:18 | DELETE | redundant | - | -\n")
    Path("audit.txt").write_bytes(
        b'a.py:2:18: NC001 comment not allowed: # stale \\u000aprint("after")\n'
    )
    assert run() == 2
    assert message in capsys.readouterr().err
    assert path.read_bytes() == source
    assert execute(sys.executable, "a.py") == before == b"before\nafter\n"
    assert main(["verify-strip", "a.py"]) == 2
    assert message in capsys.readouterr().err
    path.write_bytes(header + b'print("before")' + newline)
    assert execute(sys.executable, "a.py") == b"before\n"
    assert main(["verify-strip"]) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("header", [b"# coding: cp65001\n", b"\xef\xbb\xbf# coding: utf-8\n"])
def test_strip_accepts_utf8_alias_and_bom(repo, capsys, header):
    path = repo.write("a.py", "")
    code = 'print("é")'.encode()
    path.write_bytes(header + code + b"  # stale\n")
    repo.commit()
    before = execute(sys.executable, "a.py")
    prepare(capsys, "a.py:2:13 | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == header + code + b"\n"
    assert execute(sys.executable, "a.py") == before == "é\n".encode()
    assert main(["verify-strip"]) == 0


@pytest.mark.parametrize("name", ["a.py", "a.sh"])
def test_strip_retains_existing_nbsp_segment_behavior(repo, capsys, name):
    source = "# left\u00a0# middle  #right\n"
    path = repo.write(name, source)
    repo.commit()
    prepare(capsys, f"{name}:1:8 | DELETE | redundant | - | -")
    if name == "a.sh":
        before = execute("bash", name)
        assert run() == 2
        assert "rewritten comments do not match the review" in capsys.readouterr().err
        assert path.read_bytes() == source.encode()
        assert execute("bash", name) == before
    else:
        assert run() == 0, capsys.readouterr().err
        assert path.read_bytes() == "# left\u00a0 #right\n".encode()
        assert main(["verify-strip"]) == 0


def test_shell_strip_and_verify_treat_nbsp_as_a_command(repo, capsys):
    path = repo.write("a.sh", "")
    setup = "function \u00a0 { printf 'executed\\n'; }\n".encode()
    name = "\u00a0".encode()
    tail = b"printf 'next\\n'\n"
    path.write_bytes(setup + name + b"  # stale\n" + tail)
    repo.commit()
    before = execute("bash", "a.sh")
    prepare(capsys, "a.sh:2:4 | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == setup + name + b"\n" + tail
    assert execute("bash", "a.sh") == before == b"executed\nnext\n"
    assert main(["verify-strip"]) == 0
    path.write_bytes(setup + tail)
    assert execute("bash", "a.sh") == b"next\n"
    assert main(["verify-strip"]) == 1


@pytest.mark.parametrize(
    ("prefix", "continued"),
    [
        (b'printf "one\\n"; \\\n', True),
        (b'printf "one\\n"  # note \\\n', False),
        (b'printf "%s\\n" \\\\\n', False),
    ],
    ids=["after-semicolon", "backslash-in-comment", "escaped-backslash"],
)
def test_shell_keep_walks_back_only_actual_continuations(repo, capsys, prefix, continued):
    path = repo.write("a.sh", "")
    code = b'  printf "two\\n"'
    path.write_bytes(prefix + code + b"  # stale\n")
    repo.commit()
    before = execute("bash", "a.sh")
    prepare(capsys, "a.sh:2:19 | KEEP | external | docs | # KEEP: external constraint")
    assert run() == 0, capsys.readouterr().err
    keep = b"# KEEP: external constraint\n"
    expected = keep + prefix + code if continued else prefix + b"  " + keep + code
    assert path.read_bytes() == expected + b"\n"
    assert execute("bash", "a.sh") == before
    assert main(["verify-strip"]) == 0


def test_strip_typescript_line_block_and_jsdoc_comments(repo, capsys):
    path = repo.write(
        "a.ts",
        "// standalone\n"
        "/** Old docs\n * additional text\n */\n"
        'const é = "// literal"; // line tail\n'
        "const template = `/* literal */ ${1 /* middle */ + 2}`;\n"
        "const pair = 1 + /* old\n   note */ 2;\n",
    )
    repo.commit()
    prepare(
        capsys,
        "a.ts:1:1 | DELETE | redundant | - | -",
        "a.ts:2:1 | DELETE | redundant | - | -",
        "a.ts:5:25 | DELETE | redundant | - | -",
        "a.ts:6:37 | DELETE | redundant | - | -",
        "a.ts:7:18 | DELETE | redundant | - | -",
    )
    assert run() == 0, capsys.readouterr().err
    assert path.read_text() == (
        'const é = "// literal";\n'
        "const template = `/* literal */ ${1  + 2}`;\n"
        "const pair = 1 + \n 2;\n"
    )
    assert main(["verify-strip"]) == 0


def test_strip_jsx_removes_wrapper_and_empty_line_but_retains_keep_wrapper(repo, capsys):
    path = repo.write(
        "view.tsx",
        "const view = (\n"
        "  <section>\n"
        "    {/* stale */}\n"
        "    <div />{/* inline */}\n"
        "    {/* external */}\n"
        "    <span> // text /* still text */ </span>\n"
        "  </section>\n"
        ");\n",
    )
    repo.commit()
    prepare(
        capsys,
        "view.tsx:3:6 | DELETE | redundant | - | -",
        "view.tsx:4:13 | DELETE | redundant | - | -",
        "view.tsx:5:6 | KEEP | external | docs | /* KEEP: external invariant */",
    )
    assert run() == 0, capsys.readouterr().err
    assert path.read_text() == (
        "const view = (\n  <section>\n    <div />\n"
        "    {/* KEEP: external invariant */}\n"
        "    <span> // text /* still text */ </span>\n  </section>\n);\n"
    )
    assert main(["verify-strip"]) == 0


def test_strip_declaration_keeps_directive_and_removes_ordinary_segment(repo, capsys):
    file = repo.write("env.d.ts", "")
    file.write_bytes(
        b'\xef\xbb\xbf/// <reference types="node" /> // stale\r\n'
        b"// external\r\ndeclare const x: string;\r\n"
    )
    repo.commit()
    prepare(
        capsys,
        "env.d.ts:1:32 | DELETE | redundant | - | -",
        "env.d.ts:2:1 | KEEP | external | docs | // KEEP: external invariant",
    )
    assert run() == 0, capsys.readouterr().err
    assert file.read_bytes() == (
        b'\xef\xbb\xbf/// <reference types="node" />\r\n'
        b"// KEEP: external invariant\r\ndeclare const x: string;\r\n"
    )
    assert main(["verify-strip"]) == 0


def test_strip_refuses_to_merge_jsx_text_children_and_does_not_write_other_file(repo, capsys):
    first = repo.write("a.ts", "// stale\nconst a = 1;\n")
    source = "const view = <p>a{/* stale */}b</p>;\n"
    last = repo.write("z.tsx", source)
    repo.commit()
    prepare(
        capsys,
        "a.ts:1:1 | DELETE | redundant | - | -",
        "z.tsx:1:19 | DELETE | redundant | - | -",
    )
    assert run() == 2
    assert "rewriting would change code" in capsys.readouterr().err
    assert first.read_text() == "// stale\nconst a = 1;\n"
    assert last.read_text() == source


def test_strip_preserves_restricted_line_break_in_block_comment(repo, capsys):
    path = repo.write("a.ts", "function f() { return /* stale\n*/ 1; }\n")
    repo.commit()
    prepare(capsys, "a.ts:1:23 | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_text() == "function f() { return \n 1; }\n"
    assert main(["verify-strip"]) == 0


def test_strip_preserves_prefix_update_after_multiline_comment(repo, capsys):
    path = repo.write("a.ts", "let a = 1, b = 2;\na /* stale\u2028 */++b;\n")
    repo.commit()
    prepare(capsys, "a.ts:2:3 | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_text() == "let a = 1, b = 2;\na \u2028++b;\n"
    assert main(["verify-strip"]) == 0


def test_strip_jsx_wrapper_retained_when_another_comment_is_kept(repo, capsys):
    path = repo.write(
        "a.tsx", "const view = <p>{/* remove */ /* KEEP: outside constraint */}</p>;\n"
    )
    repo.commit()
    prepare(capsys, "a.tsx:1:18 | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_text() == "const view = <p>{ /* KEEP: outside constraint */}</p>;\n"
    assert main(["verify-strip"]) == 0


def test_strip_removes_final_comment_without_touching_preceding_line_ending(repo, capsys):
    path = repo.write("a.ts", "const x = 1;\n// obsolete")
    repo.commit()
    prepare(capsys, "a.ts:2:1 | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_bytes() == b"const x = 1;\n"


def test_strip_rejects_reference_directive_even_with_forged_audit_row(repo, capsys):
    text = '/// <reference types="node" />'
    path = repo.write("a.d.ts", text + "\n")
    repo.commit()
    prepare(capsys, "a.d.ts:1:1 | DELETE | redundant | - | -")
    assert Path("audit.txt").read_text() == ""
    Path("audit.txt").write_text(f"a.d.ts:1:1: NC001 comment not allowed: {text}\n")
    assert run() == 2
    assert "compiler directive /// <reference>" in capsys.readouterr().err
    assert path.read_text() == text + "\n"


@pytest.mark.parametrize("space", ["\u00a0", " \u2003\t", "\ufeff\u00a0"])
def test_strip_removes_only_newly_empty_unicode_whitespace_line(repo, capsys, space):
    path = repo.write("a.ts", f"const a = 1;\n{space}// obsolete\n{space}\nconst b = 2;\n")
    repo.commit()
    prepare(capsys, f"a.ts:2:{len(space) + 1} | DELETE | redundant | - | -")
    assert run() == 0, capsys.readouterr().err
    assert path.read_text() == f"const a = 1;\n{space}\nconst b = 2;\n"
