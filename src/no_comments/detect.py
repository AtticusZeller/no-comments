import codecs
import json
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

EXTENSIONS = {
    ".py": "python",
    ".pyi": "python",
    ".sh": "shell",
    ".bash": "shell",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript-module",
    ".cjs": "javascript-script",
    ".jsonc": "jsonc",
}
SHELL_INTERPRETERS = {"sh", "bash", "dash", "ksh", "ash"}
_PYTHON_INTERPRETER = re.compile(r"python[0-9.]*")


def shebang_language(first_line: bytes) -> str | None:
    if not first_line.startswith(b"#!"):
        return None
    words = first_line[2:].decode("utf-8", "replace").split()
    if words and os.path.basename(words[0]) == "env":
        words = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
    if not words:
        return None
    interpreter = os.path.basename(words[0])
    if _PYTHON_INTERPRETER.fullmatch(interpreter):
        return "python"
    if interpreter in SHELL_INTERPRETERS:
        return "shell"
    return None


def through_symlink(path: Path) -> bool:
    absolute = path.absolute()
    return any(part.is_symlink() for part in (*reversed(absolute.parents), absolute))


def effective_shebang(data: bytes) -> bytes | None:
    return data.split(b"\n", 1)[0] if data.startswith(b"#!") else None


def path_language(path: Path) -> str | None:
    if path.suffix == ".json":
        if path.name.startswith(("tsconfig", "jsconfig")):
            return "tsconfig"
        if path.parent.name == ".vscode":
            return "jsonc"
    return EXTENSIONS.get(path.suffix)


def package_files(path: Path) -> Iterator[Path]:
    if path.suffix == ".js":
        for parent in path.parents:
            if parent.name == "node_modules":
                break
            yield parent / "package.json"


def read_package_file(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def package_type(data: bytes | None) -> str | None:
    if data is None:
        return None
    try:
        package = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        return None
    if isinstance(package, dict):
        kind = package.get("type")
        if kind in ("module", "commonjs"):
            return kind
    return None


def _javascript_language(path: Path, read_package: Callable[[Path], bytes | None]) -> str:
    for candidate in package_files(path):
        data = read_package(candidate)
        if data is not None:
            return {"module": "javascript-module", "commonjs": "javascript-script"}.get(
                package_type(data) or "", "javascript"
            )
    return "javascript"


def source_language(
    path: Path, data: bytes, read_package: Callable[[Path], bytes | None] = read_package_file
) -> str | None:
    if path.suffix == ".js":
        return _javascript_language(path, read_package)
    if (lang := path_language(path)) is not None or path.suffix == ".json":
        return lang
    return shebang_language(data.removeprefix(codecs.BOM_UTF8).split(b"\n", 1)[0])


def detect_language(path: Path) -> str | None:
    path = path.absolute()
    if not path.is_file():
        return None
    if path_language(path) is not None or path.suffix == ".json":
        return source_language(path, b"")
    with path.open("rb") as handle:
        return source_language(path, handle.readline(512))
