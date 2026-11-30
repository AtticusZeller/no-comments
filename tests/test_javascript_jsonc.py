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
        "/** @jsx h */\n",
    )
    assert main(["audit", "source.js"]) == 0
    assert [line.partition(": NC001")[0] for line in findings(capsys)] == [
        f"source.js:{row}:1" for row in (1, 2, 3, 5, 6)
    ]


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


@pytest.mark.parametrize(
    "source",
    ['{"x": 1/* separator */2}', "[,]", "{,}", "[1,,]", "[NaN]", "/* unterminated", ""],
)
def test_invalid_jsonc_does_not_pass(repo, capsys, source):
    name = "tsconfig.json"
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
    for command in ("check", "audit", "verify-strip"):
        assert main([command, name]) == 0
        assert findings(capsys) == []
