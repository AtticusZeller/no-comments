import pytest

from no_comments.cli import main
from no_comments.strip import DOCSTRING_HINT

PY_BASE = (
    "import os\n"
    "\n"
    "\n"
    "def f(x):\n"
    '    """Return x plus one."""\n'
    "    # add one\n"
    "    y = x + 1  # note\n"
    "    # z = y * 2\n"
    "    return y\n"
)

SH_BASE = (
    "#!/usr/bin/env bash\n"
    "set -eu\n"
    "# greet the user\n"
    'name="world"  # default\n'
    "# echo debug\n"
    'echo "hello # $name"\n'
)


def run(capsys, *args):
    code = main(["verify-strip", *args])
    return code, capsys.readouterr().out


def strip_lines(text, *drop):
    return "".join(line for line in text.splitlines(True) if line.strip() not in drop)


def test_python_comments_removed_pass(repo, capsys):
    repo.write("a.py", PY_BASE)
    repo.commit()
    repo.write("a.py", strip_lines(PY_BASE, "# add one").replace("  # note", ""))
    assert run(capsys) == (0, "")


def test_python_docstring_removed_passes_with_note(repo, capsys):
    repo.write("a.py", PY_BASE)
    repo.write("b.py", 'def g():\n    """Only a docstring."""\n')
    repo.commit()
    repo.write("a.py", strip_lines(PY_BASE, '"""Return x plus one."""'))
    repo.write("b.py", "def g(): ...\n")
    code, out = run(capsys)
    assert code == 0
    assert out.splitlines() == [
        "a.py:5: docstring removed from f (HEAD)",
        "b.py:2: docstring removed from g (HEAD)",
        "",
        DOCSTRING_HINT,
    ]


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s.replace("x + 1", "x + 2"),
        lambda s: s.replace("    # z = y * 2\n", "    z = y * 2\n"),
        lambda s: s.replace("    # add one\n    y = x + 1  # note\n", ""),
    ],
    ids=["literal", "uncommented-code", "code-after-comment-deleted"],
)
def test_python_code_change_fails(repo, capsys, edit):
    repo.write("a.py", PY_BASE)
    repo.commit()
    repo.write("a.py", edit(PY_BASE))
    assert run(capsys) == (1, "a.py: code changed\n")


def test_shell_comments_removed_pass(repo, capsys):
    repo.write("run.sh", SH_BASE)
    repo.commit()
    repo.write("run.sh", strip_lines(SH_BASE, "# greet the user").replace("  # default", ""))
    assert run(capsys) == (0, "")


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s.replace('name="world"', 'name="there"'),
        lambda s: s.replace("# echo debug\n", "echo debug\n"),
        lambda s: s.replace("# greet the user\n" + 'name="world"  # default\n', ""),
        lambda s: s.replace('echo "hello # $name"', 'echo "hello"'),
    ],
    ids=["literal", "uncommented-code", "code-after-comment-deleted", "hash-in-string"],
)
def test_shell_code_change_fails(repo, capsys, edit):
    repo.write("run.sh", SH_BASE)
    repo.commit()
    repo.write("run.sh", edit(SH_BASE))
    assert run(capsys) == (1, "run.sh: code changed\n")


def test_syntax_error_exits_2(repo, capsys):
    repo.write("a.py", PY_BASE)
    repo.commit()
    repo.write("a.py", "def f(:\n")
    assert main(["verify-strip"]) == 2
    assert "a.py" in capsys.readouterr().err


def test_invalid_base_exits_2(repo, capsys):
    repo.write("a.py", PY_BASE)
    repo.commit()
    assert main(["verify-strip", "--base", "nope"]) == 2


def test_added_and_deleted_files_with_code_fail(repo, capsys):
    repo.write("a.py", PY_BASE)
    repo.commit()
    repo.git("rm", "-q", "a.py")
    repo.stage("b.sh", "echo hi\n")
    code, out = run(capsys)
    assert code == 1
    assert sorted(out.splitlines()) == ["a.py: code changed", "b.sh: code changed"]


def test_only_given_files_and_supported_files_are_checked(repo, capsys):
    repo.write("a.py", PY_BASE)
    repo.write("pkg/b.py", "x = 1  # note\n")
    repo.write("notes.md", "# title\n")
    repo.commit()
    repo.write("a.py", PY_BASE.replace("x + 1", "x + 2"))
    repo.write("pkg/b.py", "x = 1\n")
    repo.write("notes.md", "changed\n")
    assert run(capsys, "pkg/b.py") == (0, "")
    assert run(capsys) == (1, "a.py: code changed\n")


def test_base_ref_and_files_from_subdirectory(repo, capsys, monkeypatch):
    repo.write("pkg/b.py", "# one\nx = 1\n")
    base = repo.commit()
    repo.write("pkg/b.py", "# one\n# two\nx = 1\n")
    repo.commit()
    repo.write("pkg/b.py", "x = 1\n")
    monkeypatch.chdir(repo.root / "pkg")
    assert run(capsys, "--base", base, "b.py") == (0, "")
    repo.write("pkg/b.py", "x = 3\n")
    assert run(capsys, "--base", base, "b.py") == (1, "pkg/b.py: code changed\n")


@pytest.mark.parametrize(
    "name, before, after",
    [
        ("doc.ts", "/** Old docs */\nexport const x = 1; // old\n", "export const x = 1;\n"),
        ("env.d.ts", "declare const x: /* old */ string;\n", "declare const x: string;\n"),
        (
            "view.tsx",
            "const x = <p>\n  {/* gone */}\n  <b />\n</p>;\n",
            "const x = <p>\n  <b />\n</p>;\n",
        ),
        ("only.ts", "// old\n", ""),
        (
            "a.ts",
            'export * from "x" with { /* old */ kind: "custom" };\n',
            'export * from "x" with { kind: "custom" };\n',
        ),
    ],
)
def test_verify_strip_accepts_typescript_comment_only_changes(repo, capsys, name, before, after):
    repo.write(name, before)
    base = repo.commit()
    repo.write(name, after)
    assert run(capsys, "--base", base) == (0, "")


@pytest.mark.parametrize(
    "before, after",
    [
        ('const x = "// keep";', 'const x = "// change";'),
        ("const x = `/* keep */ ${1}`;", "const x = `/* change */ ${1}`;"),
        ("const x = <p> // text </p>;", "const x = <p> // other </p>;"),
        ("const x = <p> <b/> </p>;", "const x = <p><b/></p>;"),
        ("function f(){ return /*\n old */ 1; }", "function f(){ return 1; }"),
        ('export type * from "x";', 'export * from "x";'),
        ('import defer * as ns from "x";', 'import * as ns from "x";'),
        ('export * from "x" with { a: "old" };', 'export * from "x" with { a: "new" };'),
        ('export * from "x" with { a: "old" };', 'export * from "x";'),
    ],
)
def test_verify_strip_detects_typescript_code_changes(repo, capsys, before, after):
    repo.write("a.tsx", before)
    repo.commit()
    repo.write("a.tsx", after)
    assert run(capsys) == (1, "a.tsx: code changed\n")


@pytest.mark.parametrize(
    "before, after",
    [
        ("function f(){ return/* note\n*/ 1; }", "function f(){ return\n1; }"),
        ("function f(){ return/* note\r\n*/ 1; }", "function f(){ return\r\n1; }"),
        (
            "declare function f(x: number[]): void;\nf([\n\t1, // rationale\n\t2,\n]);",
            "declare function f(x: number[]): void;\nf([1, 2]);",
        ),
        ("const x = { a: 1, };", "const x = { a: 1 };"),
        ("f(1, 2,);", "f(1, 2);"),
        ("function f(x: number, y: number,) {}", "function f(x: number, y: number) {}"),
        ("type X = { readonly a: number, };", "type X = { readonly a: number };"),
        ("type X = [number, string,];", "type X = [number, string];"),
        ("function id<T,>(x: T) { return x; }", "function id<T>(x: T) { return x; }"),
        ("const a = [1]; f(...a,);", "const a = [1]; f(...a);"),
        ('loader.import("./dep",);', 'loader.import("./dep");'),
        ("const [x,,] = values;", "const [x,,] = values;"),
        ('export * from "x" with { mode: "test", };', 'export * from "x" with { mode: "test" };'),
    ],
)
def test_verify_strip_accepts_equivalent_ts_line_breaks_and_optional_commas(
    repo, capsys, before, after
):
    repo.write("a.ts", before + "\n")
    repo.commit()
    repo.write("a.ts", after + "\n")
    assert run(capsys) == (0, "")


@pytest.mark.parametrize(
    "before, after",
    [
        ("function f(){ return\n1; }", "function f(){ return 1; }"),
        ("const x = [1,,];", "const x = [1,];"),
        ("const x = [,];", "const x = [];"),
        ("const x = [1,,2];", "const x = [1,2];"),
        ("const [x,,] = values;", "const [x,] = values;"),
        ("const x = (1, 2);", "const x = (2);"),
        ("declare class C<T> {} new C<number>();", "declare class C<T> {} new C<number,>();"),
        ("declare function id<T>(x: T): T; id<number>(1);", "declare function id<T>(x: T): T; id<number,>(1);"),
        ("type Box<T> = T; type X = Box<number>;", "type Box<T> = T; type X = Box<number,>;"),
        ("function f(...a: number[]) {}", "function f(...a: number[],) {}"),
        ("const a = [1]; const [...rest] = a;", "const a = [1]; const [...rest,] = a;"),
        ("const a = { x: 1 }; const {...rest} = a;", "const a = { x: 1 }; const {...rest,} = a;"),
        ("const a = [1]; let rest: number[]; [...rest] = a;", "const a = [1]; let rest: number[]; [...rest,] = a;"),
    ],
)
def test_verify_strip_detects_ts_asi_and_meaningful_commas(repo, capsys, before, after):
    repo.write("a.ts", before + "\n")
    repo.commit()
    repo.write("a.ts", after + "\n")
    assert run(capsys) == (1, "a.ts: code changed\n")


@pytest.mark.parametrize(
    "name, source, required",
    [
        ("id.tsx", "const id = <T,>(x:T) => x", True),
        ("id.tsx", "const id = <const T,>(x:T) => x", True),
        ("id.tsx", "const id = async <T /* note */, /* end */>(x:T) => x", True),
        ("id.ts", "const id = <T,>(x:T) => x", False),
        ("id.tsx", "const id = <T extends unknown,>(x:T) => x", False),
        ("id.tsx", "const id = <T = string,>(x:T) => x", False),
        ("id.tsx", "const id = <T, U,>(x:T) => x", False),
        ("id.tsx", "function id<T,>(x:T) { return x }", False),
    ],
)
def test_verify_strip_type_parameter_disambiguation(repo, capsys, name, source, required):
    repo.write(name, source + "\n")
    repo.commit()
    repo.write(name, "".join(source.rsplit(",", 1)) + "\n")
    assert run(capsys) == ((1, f"{name}: code changed\n") if required else (0, ""))


def test_verify_strip_preserves_dynamic_import_trailing_comma(repo, capsys):
    repo.write("dep.ts", "export const value = 1;\n")
    repo.write("a.ts", 'export const p = import("./dep");\n')
    repo.commit()
    repo.write("a.ts", 'export const p = import("./dep", /* note */);\n')
    assert run(capsys) == (1, "a.ts: code changed\n")


@pytest.mark.parametrize("operator", ["++", "--"])
@pytest.mark.parametrize("separator", ["\n", "\r", "\r\n", "\u2028", "\u2029"])
def test_verify_strip_accepts_line_break_before_prefix_update(repo, capsys, operator, separator):
    before = f"let a = 1, b = 2;\na /* note{separator} */{operator}b;\n"
    after = f"let a = 1, b = 2;\na{separator}{operator}b;\n"
    repo.write("a.ts", before)
    repo.commit()
    assert main(["audit", "a.ts"]) == 0
    assert "a.ts:2:3: NC001 comment not allowed:" in capsys.readouterr().out
    repo.write("a.ts", after)
    assert run(capsys) == (0, "")


@pytest.mark.parametrize("statement", ["a ++b;", "a /* note\n */++;", "(a /* note\n */++b);"])
def test_update_recovery_does_not_accept_invalid_syntax(repo, capsys, statement):
    repo.write("a.ts", f"let a = 1, b = 2;\n{statement}\n")
    assert main(["audit", "a.ts"]) == 2
    assert "could not parse TypeScript" in capsys.readouterr().err
