import re
from collections.abc import Sequence

from no_comments.langs import Comment, Kind, typescript

COMMON_PREFIXES = ("KEEP:", "SPDX-License-Identifier:")
PYTHON_PREFIXES = (
    "noqa",
    "type:",
    "pyright:",
    "ty:",
    "mypy:",
    "pragma:",
    "fmt:",
    "isort:",
    "ruff:",
    "pylint:",
)
SHELL_PREFIXES = ("shellcheck",)
_ESLINT_PREFIX = "eslint-disable"
_PRETTIER_PREFIX = "prettier-ignore"
_GLOBAL_PREFIX = "global"
JAVASCRIPT_PREFIXES = (_ESLINT_PREFIX, _PRETTIER_PREFIX, _GLOBAL_PREFIX, "@ts-check", "@jsx*")
_ESLINT_DISABLE = re.compile(rf"{_ESLINT_PREFIX}(?:-line|-next-line)?(?=\s|$)")
_ESLINT_GLOBAL = re.compile(rf"{_GLOBAL_PREFIX}\s+\S")
_CODING = re.compile(r"coding[:=]")
_TRAILING_HASH = re.compile(r"\s#")


def _javascript_directive(comment: Comment) -> bool:
    text = comment.body
    return (
        _ESLINT_DISABLE.match(text) is not None
        or text == _PRETTIER_PREFIX
        or (comment.text.startswith("/*") and _ESLINT_GLOBAL.match(text) is not None)
        or typescript.is_javascript_compiler_directive(comment)
    )


def is_allowed(lang: str, comment: Comment, extra: Sequence[re.Pattern[str]] = ()) -> bool:
    text = comment.body
    if comment.kind is Kind.DOCSTRING:
        return text.startswith("KEEP:") or any(pattern.search(text) for pattern in extra)
    if comment.line == 1 and comment.col == 1 and comment.text.startswith("#!"):
        return True
    if text.startswith(COMMON_PREFIXES):
        return True
    if lang == "python" and comment.line <= 2 and _CODING.search(text):
        return True
    if lang in typescript.LANGUAGES and typescript.is_directive(comment):
        return True
    if lang in typescript.JAVASCRIPT_LANGUAGES and _javascript_directive(comment):
        return True
    tool_prefixes = {"python": PYTHON_PREFIXES, "shell": SHELL_PREFIXES}.get(lang, ())
    if text.startswith(tool_prefixes) and not _TRAILING_HASH.search(text):
        return True
    return any(pattern.search(text) for pattern in extra)
