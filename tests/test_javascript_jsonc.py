import codecs

import pytest

from no_comments.cli import main

JS_FILES = ["config.js", "view.jsx", "config.mjs", "config.cjs"]
JSONC_FILES = [
    "frontend/tsconfig.json",
    "frontend/tsconfig.node.json",
    "jsconfig.json",
    "tools/jsconfig.build.json",
    ".vscode/settings.json",
    "project/.vscode/launch.json",
    "biome.jsonc",
    "nested/example.jsonc",
]
MARKERS = r'"https://example.test/* literal */ // literal \"escaped\""'


def findings(capsys):
    output = capsys.readouterr()
    assert not output.err
    return [line for line in output.out.splitlines() if " NC001 " in line]


def strip_review(repo, entries):
    repo.write("audit.txt", "\n".join(entries) + "\n")
    rows = [line.split(": NC001", 1)[0] for line in entries]
    repo.write(
        "review.txt",
        f"{rows[0]} | DELETE | obsolete | - | -\n"
        f"{rows[1]} | KEEP | external | docs | /* KEEP: constraint */\n",
    )
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 0


@pytest.mark.parametrize("name", JS_FILES)
def test_javascript_checks_and_strips_only_ordinary_comments(repo, capsys, name):
    header = (
        "#!/usr/bin/env node\n"
        "// @ts-check\n"
        "/** @jsx h @jsxFrag Frag @jsxImportSource preact @jsxRuntime classic */\n"
        "/* global h, Frag:readonly */\n"
        "/* eslint-disable no-unused-vars */\n"
        "// eslint-disable-next-line no-console\n"
        "// biome-ignore format: preserve layout\n"
        "// prettier-ignore\n"
    )
    code = f"const url = {MARKERS};\n" + r"const pattern = /\/\/|\/\*/;" + "\n"
    code += 'const value = 1;\nconst template = `// text ${url}`;\n'
    if name.endswith(".mjs"):
        code += 'export { default } from "./dep.json" with { type: "json" };\n'
    if name.endswith(".cjs"):
        code += "module.exports = { value };\n"
    view = "const view = <p>// JSX text{}</p>;\n" if name.endswith(".jsx") else ""
    ordinary = view.format("{/* ordinary */}") if view else "/* ordinary */\n"
    after = header + code + ordinary + "const limit = 1; // external\n"
    repo.write(name, header + code + view.format("") + "const limit = 1;\n")
    repo.commit()
    sample = repo.stage(name, after)
    assert main(["check", name]) == 1
    reported = findings(capsys)
    assert len(reported) == 2
    assert reported[0].endswith("/* ordinary */")
    assert reported[1].endswith("// external")
    assert main(["audit", name]) == 0
    assert findings(capsys) == reported
    repo.commit()
    strip_review(repo, reported)
    expected_view = "const view = <p>// JSX text</p>;\n" if view else ""
    cleaned = header + code + expected_view + "const limit = 1; // KEEP: constraint\n"
    assert sample.read_text() == cleaned
    assert main(["verify-strip", name]) == 0
    assert main(["audit", name]) == 0
    assert findings(capsys) == []
    sample.write_text(cleaned.replace("limit = 1", "limit = 2"))
    assert main(["verify-strip", name]) == 1
    assert f"{name}: code changed" in capsys.readouterr().out
    sample.write_text(cleaned.replace("// @ts-check\n", ""))
    assert main(["verify-strip", name]) == 1
    assert "compiler directive changed: @ts-check" in capsys.readouterr().out
    sample.write_text(cleaned.removeprefix("#!/usr/bin/env node\n"))
    assert main(["verify-strip", name]) == 1
    assert f"{name}: code changed" in capsys.readouterr().out


def test_javascript_reports_inactive_and_lookalike_directives(repo, capsys):
    repo.write(
        "source.js",
        "// eslint-disablement\n"
        "/* prettier-ignore-later */\n"
        "// global window\n"
        "const view = <p />;\n"
        "// @ts-check\n"
        "/* @jsx h */\n",
    )
    assert main(["audit", "source.js"]) == 0
    assert [line.partition(": NC001")[0] for line in findings(capsys)] == [
        f"source.js:{row}:1" for row in (1, 2, 3, 5, 6)
    ]


@pytest.mark.parametrize(
    "comment, protected",
    [
        ("/* @jsxRuntime automatic */", "@jsxRuntime"),
        ("/* Prose mentions @jsxRuntime choices. */", None),
        ("/** Prose mentions @jsxRuntime choices. */", "JSDoc"),
    ],
)
def test_javascript_verifies_jsx_runtime_separately_from_jsdoc(repo, capsys, comment, protected):
    code = "const view = <p />;\n"
    repo.write("view.jsx", comment + "\n" + code)
    repo.commit()
    repo.write("view.jsx", code)
    assert main(["verify-strip"]) == int(protected is not None)
    output = capsys.readouterr().out
    if protected is None:
        assert not output
    else:
        assert output == f"view.jsx: code changed (compiler directive changed: {protected})\n"


def test_javascript_type_jsdoc_is_allowed_but_cannot_be_stripped(repo, capsys):
    name = "echo.mjs"
    anchor = "const other = 1;"
    jsdoc = "/** @param {string} s */"
    code = "export function echo(s) { return s; }\n"
    source = f"{anchor}\n{jsdoc}\n{code}"
    sample = repo.stage(name, source)
    assert main(["check", name]) == 0
    assert findings(capsys) == []
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == []
    repo.write("audit.txt", f"{name}:2:1: NC001 comment not allowed: {jsdoc}\n")
    for action, suggestion in [("DELETE", "-"), ("KEEP", "// KEEP: external")]:
        repo.write("review.txt", f"{name}:2:1 | {action} | obsolete | - | {suggestion}\n")
        assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 2
        assert "compiler directive JSDoc" in capsys.readouterr().err
        assert sample.read_text() == source
    for changed in (
        f"{anchor}\n{code}",
        source.replace("{string}", "{number}"),
        f"{anchor} {jsdoc}\n{code}",
    ):
        sample.write_text(changed)
        assert main(["verify-strip", name]) == 1
        assert "compiler directive changed: JSDoc" in capsys.readouterr().out
    sample.write_text(source.replace(jsdoc, f"{jsdoc}\n// ordinary"))
    assert main(["verify-strip", name]) == 1
    assert "compiler directive changed: JSDoc" in capsys.readouterr().out
    sample.write_text(source + "// ordinary after the declaration\n")
    assert main(["verify-strip", name]) == 0


def test_javascript_jsdoc_tags_and_ordinary_documentation_are_distinct(repo, capsys):
    name = "types.cjs"
    source = (
        "/** @typedef {{ label: string }} Entry */\n"
        "/** @type {Entry} */\n"
        "const entry = { label: 'value' };\n"
        "/** @returns {Entry} */\n"
        "function get() { return entry; }\n"
        "/** Documents the entry with {@link get}. */\n"
        "module.exports = { entry, get };\n"
        "/** Documents the entry. */\n"
    )
    sample = repo.stage(name, source)
    expected = [f"{name}:8:1: NC001 comment not allowed: /** Documents the entry. */"]
    assert main(["check", name]) == 1
    assert findings(capsys) == expected
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == expected
    repo.write("audit.txt", expected[0] + "\n")
    repo.write("review.txt", f"{name}:8:1 | DELETE | obsolete | - | -\n")
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 0
    assert main(["verify-strip", name]) == 0
    assert sample.read_text() == source.removesuffix("/** Documents the entry. */\n")


def test_jsdoc_attachment_ignores_newlines_inside_another_block_comment(repo, capsys):
    name = "echo.mjs"
    prefix = "const other = 1; /* ordinary\n */"
    jsdoc = "/** @param {string} s */"
    code = "export function echo(s) { return s; }\n"
    sample = repo.write(name, f"{prefix}\n{jsdoc}\n{code}")
    repo.commit()
    detached = f"{prefix} {jsdoc}\n{code}"
    sample.write_text(detached)
    assert main(["verify-strip", name]) == 1
    assert "compiler directive changed: JSDoc" in capsys.readouterr().out
    assert main(["audit", name]) == 0
    entries = findings(capsys)
    assert len(entries) == 1
    repo.write("audit.txt", entries[0] + "\n")
    location = entries[0].partition(": NC001")[0]
    repo.write("review.txt", f"{location} | DELETE | obsolete | - | -\n")
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 2
    assert "rewriting would change compiler directive JSDoc" in capsys.readouterr().err
    assert sample.read_text() == detached


@pytest.mark.parametrize(
    "prose",
    [
        "/** `@param {string} s` is an example. */",
        "/**\n * Example:\n * `@param {string} s`\n */",
        "/** See the @param documentation. */",
    ],
)
def test_jsdoc_type_tags_in_prose_and_backticks_are_conservatively_protected(repo, capsys, prose):
    name = "echo.mjs"
    typed = "/**\n * @param {string} t\n */\nexport function typed(t) { return t; }\n"
    code = "export function echo(s) { return s; }\n"
    source = f"{prose}\n{code}{typed}"
    sample = repo.stage(name, source)
    assert main(["check", name]) == 0
    assert findings(capsys) == []
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == []
    repo.write("audit.txt", "")
    repo.write("review.txt", f"{name}:1:1 | DELETE | obsolete | - | -\n")
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 2
    assert "compiler directive JSDoc" in capsys.readouterr().err
    assert sample.read_text() == source
    sample.write_text(code + typed)
    assert main(["verify-strip", name]) == 1
    assert "compiler directive changed: JSDoc" in capsys.readouterr().out


def test_inline_jsdoc_type_tag_protects_the_entire_block(repo, capsys):
    name = "echo.mjs"
    jsdoc = "/** @example Echo value. @param {string} s @returns {string} */"
    code = "export function echo(s) { return s; }\n"
    sample = repo.stage(name, f"{jsdoc}\n{code}")
    assert main(["check", name]) == 0
    assert findings(capsys) == []
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == []
    sample.write_text(sample.read_text().replace("Echo value.", "Return value."))
    assert main(["verify-strip", name]) == 1
    assert "compiler directive changed: JSDoc" in capsys.readouterr().out


@pytest.mark.parametrize(
    "body",
    [r"@\u0070aram {string} s", r"@par\u0061m {string} s", r"@\u{70}aram {string} s", r"path\name"],
)
def test_jsdoc_with_backslash_is_protected_without_decoding(repo, capsys, body):
    name = "echo.mjs"
    comment = f"/** {body} */"
    code = "export function echo(s) { return s; }\n"
    sample = repo.stage(name, f"{comment}\n{code}")
    assert main(["check", name]) == 0
    assert findings(capsys) == []
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == []
    repo.write("audit.txt", "")
    repo.write("review.txt", f"{name}:1:1 | DELETE | obsolete | - | -\n")
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 2
    assert "compiler directive JSDoc" in capsys.readouterr().err
    assert sample.read_text() == f"{comment}\n{code}"
    for changed in (code, f"{comment}\r\n{code}"):
        sample.write_bytes(changed.encode())
        assert main(["verify-strip", name]) == 1
        assert "compiler directive changed: JSDoc" in capsys.readouterr().out


def test_jsdoc_verify_protects_exact_trivia_on_both_sides(repo, capsys):
    name = "echo.mjs"
    prefix = "const other = 1;"
    jsdoc = "/** @param {string} s */"
    code = "export function echo(s) { return s; }\n"
    sample = repo.write(name, f"{prefix}\n{jsdoc}\n{code}")
    repo.commit()
    for before, after in (("\u2028", "\n"), ("\n", "\u2028"), ("\n", "\r\n"), ("\n", "\n\n")):
        sample.write_bytes(f"{prefix}{before}{jsdoc}{after}{code}".encode())
        assert main(["verify-strip", name]) == 1
        assert "compiler directive changed: JSDoc" in capsys.readouterr().out


def test_verify_strip_rejects_package_type_change_even_without_javascript_diff(repo, capsys):
    name = "nested/package.json"
    package = repo.write(name, '{"type":"commonjs","name":"fixture"}\n')
    repo.write("nested/example.js", "module.exports = 1;\n")
    repo.commit()
    package.write_text('{"type":"module","name":"fixture"}\n')
    for paths in ([], [name], ["nested/example.js"]):
        assert main(["verify-strip", *paths]) == 1
        assert f"{name}: code changed (package.json changed)" in capsys.readouterr().out
    package.write_text('{"name":"new-name","type":"commonjs"}\n')
    assert main(["verify-strip"]) == 1
    assert "package.json changed" in capsys.readouterr().out
    package.unlink()
    assert main(["verify-strip"]) == 1
    assert "package.json changed" in capsys.readouterr().out


@pytest.mark.parametrize(
    "before, after",
    [(None, "{}\n"), ("{}\n", None), ("{}\n", "{invalid\n"), ("{}\n", "{ }\n")],
    ids=["added", "deleted", "invalid", "formatting"],
)
def test_verify_strip_rejects_package_manifest_changes_without_parsing(repo, capsys, before, after):
    name = "nested/package.json"
    script = "nested/example.js"
    repo.write("package.json", '{"type":"module"}\n')
    repo.write(script, "console.log(typeof module);\n")
    if before is not None:
        repo.write(name, before)
    repo.commit()
    if before is None and after is not None:
        repo.write(name, after)
        assert main(["verify-strip"]) == 0
        assert main(["verify-strip", name]) == 1
        assert "package.json changed" in capsys.readouterr().out
    if after is None:
        (repo.root / name).unlink()
    else:
        repo.stage(name, after)
    for paths in ([], [script], [name]):
        assert main(["verify-strip", *paths]) == 1
        assert f"{name}: code changed (package.json changed)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name, package, code",
    [
        ("src/explicit.mjs", '{"type":"commonjs"}\n', "export const value = 1;\n"),
        ("src/scoped.js", '{"type":"module"}\n', "const value = 1;\n"),
        ("src/inferred.js", None, "export const value = 1;\n"),
        ("src/inferred.js", None, "function here() { return import.meta.url; }\n"),
        ("src/inferred.js", None, "await Promise.resolve();\n"),
    ],
)
def test_annex_b_is_rejected_in_javascript_modules(repo, capsys, name, package, code):
    config = repo.write("package.json", package) if package else None
    repo.write(name, code)
    repo.commit()
    sample = repo.stage(name, "<!-- header\n" + code)
    if config is not None and name.endswith(".js"):
        config.write_text('{"type":"commonjs"}\n')
    assert main(["check", name]) == 2
    assert "HTML comments are not allowed in JavaScript modules" in capsys.readouterr().err
    if config is not None:
        config.write_text(package)
    for command in ("audit", "verify-strip"):
        assert main([command, name]) == 2
        assert "HTML comments are not allowed in JavaScript modules" in capsys.readouterr().err
    repo.write("audit.txt", f"{name}:1:1: NC001 comment not allowed: <!-- header\n")
    repo.write("review.txt", f"{name}:1:1 | DELETE | obsolete | - | -\n")
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 2
    assert "HTML comments are not allowed in JavaScript modules" in capsys.readouterr().err
    assert sample.read_text() == "<!-- header\n" + code


def test_annex_b_uses_nearest_package_scope_and_not_nested_await(repo, capsys):
    source = "<!-- note\nasync function load() { return await import('./dep.mjs'); }\n"
    repo.write("package.json", '{"type":"module"}\n')
    repo.write("nested/package.json", '{"type":"commonjs"}\n')
    repo.write("auto/package.json", "{}\n")
    for name in ("nested/legacy.js", "auto/legacy.js"):
        repo.stage(name, source)
        assert main(["check", name]) == 1
        assert findings(capsys) == [f"{name}:1:1: NC001 comment not allowed: <!-- note"]
        assert main(["audit", name]) == 0
        assert findings(capsys) == [f"{name}:1:1: NC001 comment not allowed: <!-- note"]


def test_annex_b_check_and_verify_read_the_package_for_each_snapshot(repo, capsys, monkeypatch):
    name = "legacy.js"
    source = "<!-- note\nconst value = 1;\n"
    package = repo.write("package.json", '{"type":"commonjs"}\n')
    repo.write(name, source)
    base = repo.commit()
    repo.stage("package.json", '{"type":"module"}\n')
    repo.stage(name, source.replace("1;", "2;"))
    target = repo.commit()
    package.write_text('{"type":"commonjs"}\n')
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", target)
    assert main(["check", name]) == 2
    assert "HTML comments are not allowed in JavaScript modules" in capsys.readouterr().err
    repo.write(name, source.removeprefix("<!-- note\n"))
    assert main(["verify-strip", "--base", target, name]) == 1
    assert "package.json changed" in capsys.readouterr().out
    assert main(["verify-strip", "--base", base, name]) == 0
    package.write_text('{"type":"module"}\n')
    assert main(["verify-strip", "--base", target, name]) == 2
    assert "HTML comments are not allowed in JavaScript modules" in capsys.readouterr().err


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_commonjs_annex_b_line_comments_are_checked_and_stripped(repo, capsys, newline):
    name = "legacy.cjs"
    repo.write("package.json", '{"type":"module"}\n')
    code = newline.join(['let i = 1;', 'module.exports = { result: i-->0, literal: "<!-- text -->" };', ''])
    repo.write(name, code)
    repo.commit()
    source = f"<!-- banner{newline}{code}  --> footer{newline}"
    sample = repo.stage(name, source)
    footer = f"1:{len('<!-- banner' + newline + code) + 3}" if newline == "\r" else "4:3"
    expected = [
        f"{name}:1:1: NC001 comment not allowed: <!-- banner",
        f"{name}:{footer}: NC001 comment not allowed: --> footer",
    ]
    assert main(["check", name]) == 1
    assert findings(capsys) == expected
    assert main(["audit", name]) == 0
    assert findings(capsys) == expected
    repo.commit()
    sample.write_text(code)
    assert main(["verify-strip", name]) == 0
    sample.write_text(source)
    strip_review(repo, expected)
    assert sample.read_bytes() == f"{code}  --> KEEP: constraint{newline}".encode()
    assert main(["verify-strip", name]) == 0
    assert main(["audit", name]) == 0
    assert findings(capsys) == []


@pytest.mark.parametrize("name", JSONC_FILES)
def test_jsonc_checks_and_strips_with_parsed_values(repo, capsys, name):
    before = (
        "{\n  // KEEP: permitted\n"
        f'  "链接": {MARKERS},\n'
        '  "enabled": true,\n'
        '  "values": [9007199254740993, null,],\n}\n'
    )
    repo.write(name, before)
    repo.commit()
    source = before.replace("  // KEEP", "  // ordinary\n  // KEEP").replace(
        'true,', 'true, /* external */'
    )
    sample = repo.stage(name, source)
    assert main(["check", name]) == 1
    expected = [
        f"{name}:2:3: NC001 comment not allowed: // ordinary",
        f"{name}:5:20: NC001 comment not allowed: /* external */",
    ]
    assert findings(capsys) == expected
    assert main(["audit", name]) == 0
    assert findings(capsys) == expected
    repo.commit()
    strip_review(repo, expected)
    assert sample.read_text() == before.replace("true,", "true, /* KEEP: constraint */")
    assert main(["verify-strip", name]) == 0
    assert main(["audit", name]) == 0
    assert findings(capsys) == []
    equivalent = (
        '{"values": [9007199254740993.0, null], "enabled": true, '
        f'"\\u94fe\\u63a5": {MARKERS}}}\n'
    )
    sample.write_text(equivalent)
    assert main(["verify-strip", name]) == 0
    for changed in (
        equivalent.replace("true", "1"),
        equivalent.replace("9007199254740993.0", "9007199254740992.0"),
        equivalent.replace('[9007199254740993.0, null]', '[null, 9007199254740993.0]'),
    ):
        sample.write_text(changed)
        assert main(["verify-strip", name]) == 1
        assert f"{name}: code changed" in capsys.readouterr().out


def test_jsonc_multiline_diff_and_rewrite_keep_utf8_bom_and_crlf(repo, capsys):
    name = "tsconfig.json"
    source = '{\r\n  "链接": /* old\r\n     comment */ 1,\r\n}\r\n'
    sample = repo.write(name, "\ufeff" + source)
    repo.commit()
    repo.stage(name, "\ufeff" + source.replace("comment", "new"))
    assert main(["check", name]) == 1
    finding = f"{name}:2:9: NC001 comment not allowed: /* old\\n     new */"
    assert findings(capsys) == [finding]
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == [finding]
    repo.write("audit.txt", finding + "\n")
    repo.write("review.txt", f"{name}:2:9 | DELETE | obsolete | - | -\n")
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 0
    assert sample.read_bytes() == codecs.BOM_UTF8 + '{\r\n  "链接": \r\n 1,\r\n}\r\n'.encode()
    assert main(["verify-strip", name]) == 0


def test_relative_vscode_config_is_detected_from_vscode_directory(repo, capsys, monkeypatch):
    config = repo.stage(".vscode/settings.json", "// note\n{}\n")
    monkeypatch.chdir(config.parent)
    assert main(["audit", "settings.json"]) == 0
    assert findings(capsys) == ["settings.json:1:1: NC001 comment not allowed: // note"]


@pytest.mark.parametrize("name", ["frontend/tsconfig.json", "tools/jsconfig.base.json"])
def test_comments_only_typescript_and_javascript_configs_compare_as_empty_objects(repo, capsys, name):
    repo.write(name, "")
    repo.commit()
    sample = repo.stage(name, "// default setup\n/* another explanation */\n")
    expected = [
        f"{name}:1:1: NC001 comment not allowed: // default setup",
        f"{name}:2:1: NC001 comment not allowed: /* another explanation */",
    ]
    assert main(["check", name]) == 1
    assert findings(capsys) == expected
    repo.commit()
    assert main(["audit", name]) == 0
    assert findings(capsys) == expected
    repo.write("audit.txt", "\n".join(expected) + "\n")
    repo.write(
        "review.txt",
        "".join(f"{name}:{line}:1 | DELETE | obsolete | - | -\n" for line in (1, 2)),
    )
    assert main(["strip", "review.txt", "--audit", "audit.txt"]) == 0
    assert sample.read_bytes() == b""
    assert main(["verify-strip", name]) == 0
    sample.write_text("{}\n")
    assert main(["verify-strip", name]) == 0
    sample.write_text('{"compilerOptions": {}}\n')
    assert main(["verify-strip", name]) == 1
    assert f"{name}: code changed" in capsys.readouterr().out


@pytest.mark.parametrize(
    "name, source",
    [
        ("tsconfig.json", '{"x": 1/* separator */2}'),
        ("tsconfig.json", "[,]"),
        ("tsconfig.json", "{,}"),
        ("tsconfig.json", "[1,,]"),
        ("tsconfig.json", "[NaN]"),
        ("tsconfig.json", "/* unterminated"),
        ("biome.jsonc", ""),
        (".vscode/settings.json", "// no root value\n"),
    ],
)
def test_invalid_jsonc_does_not_pass(repo, capsys, name, source):
    repo.write(name, "{}\n")
    repo.commit()
    repo.stage(name, source)
    for command in ("audit", "verify-strip"):
        assert main([command, name]) == 2
        assert f"{name}: invalid JSONC" in capsys.readouterr().err
    if source:
        assert main(["check", name]) == 2
        assert f"{name}: invalid JSONC" in capsys.readouterr().err


@pytest.mark.parametrize("source", ['null\n', '{}\n'])
@pytest.mark.parametrize("change", ["add", "delete"])
def test_jsonc_file_presence_changes_are_not_comment_only(repo, capsys, source, change):
    name = "tsconfig.json"
    if change == "delete":
        sample = repo.write(name, source)
        repo.commit()
        sample.unlink()
    else:
        repo.commit()
        repo.write(name, source)
    assert main(["verify-strip", name]) == 1
    assert f"{name}: code changed" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["package.json", "nested/config.json", ".vscode/nested/a.json"])
def test_ordinary_json_is_not_treated_as_jsonc(repo, capsys, name):
    repo.write(name, '{"x": 1}\n')
    repo.commit()
    repo.stage(name, '{"x": 2 /* not in scope */}\n')
    for command in ("check", "audit"):
        assert main([command, name]) == 0
        assert findings(capsys) == []
    if name != "package.json":
        assert main(["verify-strip", name]) == 0
        assert findings(capsys) == []
