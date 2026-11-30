import ast
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from no_comments.detect import (
    effective_shebang,
    package_type,
    read_package_file,
    source_language,
)
from no_comments.diff import _git_bytes, git, snapshot_packages
from no_comments.langs import ParseError, jsonc, python, shell, typescript

DOCSTRING_HINT = (
    "删掉的 docstring 可能被 typer、click、FastAPI 等框架当作帮助文本或接口描述读取（`__doc__`），"
    "确认这些位置不依赖它，或改成显式传入 help=、description=。"
)


@dataclass
class StripReport:
    changed: list[str] = field(default_factory=list)
    directives: dict[str, list[str]] = field(default_factory=dict)
    package_changes: dict[str, str] = field(default_factory=dict)
    removed_docstrings: list[tuple[str, int, str]] = field(default_factory=list)


def _is_noop(node: ast.stmt) -> bool:
    if isinstance(node, ast.Pass):
        return True
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and (isinstance(node.value.value, str) or node.value.value is Ellipsis)
    )


def python_code(source: str) -> str:
    tree = python.parse_tree(source)
    for node in list(ast.walk(tree)):
        for name, value in ast.iter_fields(node):
            if isinstance(value, list) and value and all(isinstance(v, ast.stmt) for v in value):
                setattr(node, name, [stmt for stmt in value if not _is_noop(stmt)])
    return ast.dump(tree)


def docstring_owners(source: str) -> dict[str, int]:
    tree = python.parse_tree(source)
    found: dict[str, int] = {}
    if ast.get_docstring(tree, clean=False) is not None:
        found["<module>"] = tree.body[0].lineno

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + child.name
                if ast.get_docstring(child, clean=False) is not None:
                    found[name] = child.body[0].lineno
                visit(child, name + ".")
            else:
                visit(child, prefix)

    visit(tree, "")
    return found


def changed_header(before: bytes, after: bytes, lang: str) -> str | None:
    if effective_shebang(before) != effective_shebang(after):
        return "effective shebang changed"
    if lang == "python" and python.effective_encoding(before) != python.effective_encoding(after):
        return "effective Python encoding declaration changed"
    return None


def _decode(data: bytes | None, label: str) -> str:
    if data is None:
        return ""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError(f"{label}: not UTF-8") from exc


def _base_blob(base: str, path: str) -> bytes | None:
    listed = _git_bytes("ls-tree", "-z", "--full-tree", base, "--", path)
    if not listed:
        return None
    if b" blob " not in listed.split(b"\t", 1)[0]:
        return None
    return _git_bytes("cat-file", "blob", f"{base}:{path}")


def _changed_paths(base: str) -> list[str]:
    listed = _git_bytes(
        "-c",
        "core.quotepath=off",
        "diff",
        "--name-only",
        "-z",
        "--no-renames",
        "--no-relative",
        "--no-ext-diff",
        "--no-textconv",
        base,
        "--",

    )
    return [path for path in listed.decode("utf-8", "replace").split("\0") if path]


def _compare_package_type(base: str, root: Path, path: str, report: StripReport) -> None:
    before = package_type(_base_blob(base, path))
    after = package_type(read_package_file(root / path))
    if before != after:
        report.changed.append(path)
        report.package_changes[path] = f"{before or 'unspecified'} -> {after or 'unspecified'}"


def verify(base: str, files: Sequence[str]) -> StripReport:
    git("rev-parse", "--verify", f"{base}^{{commit}}")
    root = Path(git("rev-parse", "--show-toplevel").strip()).resolve()
    changed_paths = _changed_paths(base)
    paths = changed_paths
    if files:
        paths = [
            os.path.relpath(Path(name).absolute().parent.resolve() / Path(name).name, root)
            for name in files
        ]
    report = StripReport()
    for path in dict.fromkeys(path for path in [*changed_paths, *paths] if Path(path).name == "package.json"):
        _compare_package_type(base, root, path, report)
    if report.package_changes:
        return report
    packages = snapshot_packages(base, paths)
    for path in paths:
        disk = root / path
        work_bytes = disk.read_bytes() if disk.is_file() else None
        base_bytes = _base_blob(base, path)
        work_lang = source_language(disk, work_bytes or b"")
        base_lang = source_language(Path(path), base_bytes or b"", packages.get)
        lang = work_lang or base_lang
        if lang is None:
            continue
        try:
            if lang == "python":
                python.require_utf8(base_bytes or b"")
                python.require_utf8(work_bytes or b"")
            base_source = _decode(base_bytes, f"{path} ({base})")
            work_source = _decode(work_bytes, path)
            if base_bytes == work_bytes and base_lang == work_lang:
                continue
            if changed_header(base_bytes or b"", work_bytes or b"", lang):
                report.changed.append(path)
                continue
            if lang == "python":
                same = python_code(base_source) == python_code(work_source)
                if same:
                    kept = docstring_owners(work_source)
                    report.removed_docstrings += [
                        (path, line, name)
                        for name, line in docstring_owners(base_source).items()
                        if name not in kept
                    ]
            elif lang == "shell":
                same = shell.code_lines(base_source) == shell.code_lines(work_source)
            elif lang in jsonc.LANGUAGES:
                before = (
                    (jsonc.parse(base_source.encode(), lang).value,) if base_bytes is not None else ()
                )
                after = (
                    (jsonc.parse(work_source.encode(), lang).value,) if work_bytes is not None else ()
                )
                same = before == after
            else:
                before_lang = base_lang or lang
                after_lang = work_lang or lang
                changed = typescript.changed_directives(
                    typescript.compiler_directives(base_source, before_lang),
                    typescript.compiler_directives(work_source, after_lang),
                )
                if changed:
                    report.directives[path] = changed
                    report.changed.append(path)
                    continue
                same = typescript.code_signature(base_source, before_lang) == typescript.code_signature(
                    work_source, after_lang
                )
        except ParseError as exc:
            raise ParseError(f"{path}: {exc}") from exc
        if not same:
            report.changed.append(path)
    return report


def run_verify_strip(base: str, files: Sequence[str]) -> int:
    report = verify(base, files)
    for path in report.changed:
        directives = report.directives.get(path)
        details = ""
        if package_change := report.package_changes.get(path):
            details = f" (package.json type changed: {package_change})"
        elif directives:
            details = f" (compiler directive changed: {', '.join(directives)})"
        print(f"{path}: code changed{details}")
    for path, line, name in report.removed_docstrings:
        print(f"{path}:{line}: docstring removed from {name} ({base})")
    if report.removed_docstrings:
        print()
        print(DOCSTRING_HINT)
    return 1 if report.changed else 0
