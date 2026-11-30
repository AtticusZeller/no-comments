import json
import re
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from no_comments.langs import Comment, CommentSpan, SyntaxParseError, block_comment

_TOKEN = re.compile(
    rb'"(?:[^"\\]|\\[\s\S])*"|//[^\r\n]*|/\*[\s\S]*?\*/|[^ \t\r\n{}\[\],:"/]+|[^ \t\r\n]'
)
_NON_NEWLINE = re.compile(rb"[^\r\n]")
NEWLINES = re.compile(rb"\r\n|[\r\n]")
LANGUAGES = {"jsonc": False, "tsconfig": True}


@dataclass(frozen=True)
class JsonNumber:
    value: Decimal


Value = bool | str | JsonNumber | list["Value"] | dict[str, "Value"] | None


@dataclass(frozen=True)
class Document:
    value: Value
    comments: list[CommentSpan]


def _number(text: str) -> JsonNumber:
    return JsonNumber(Decimal(text))


def _invalid_constant(text: str) -> Value:
    raise ValueError(f"unexpected constant {text}")


def parse(data: bytes, lang: str) -> Document:
    masked = bytearray(data)
    starts = [0, *(match.end() for match in re.finditer(rb"\n", data))]
    comments = []
    previous = b""
    trailing_comma = None
    for token in _TOKEN.finditer(data):
        raw = token[0]
        start, end = token.span()
        if raw.startswith((b"//", b"/*")):
            row = bisect_right(starts, start)
            col = len(data[starts[row - 1] : start].decode()) + 1
            text = raw.decode()
            if raw.startswith(b"//"):
                item = Comment(row, col, text.rstrip(), content=text[2:].strip())
            else:
                item = block_comment(row, col, text, bisect_right(starts, end - 1))
            comments.append(CommentSpan(item, start, end))
            masked[start:end] = _NON_NEWLINE.sub(b" ", raw)
            continue
        if raw in {b"]", b"}"} and trailing_comma is not None:
            masked[trailing_comma] = 32
        trailing_comma = (
            start if raw == b"," and previous not in {b"", b",", b"{", b"[", b":"} else None
        )
        previous = raw
    if not previous and LANGUAGES[lang]:
        return Document({}, comments)
    try:
        value = json.loads(
            masked.decode(), parse_int=_number, parse_float=_number, parse_constant=_invalid_constant
        )
    except (ValueError, RecursionError, InvalidOperation) as exc:
        raise SyntaxParseError(f"invalid JSONC: {exc}") from exc
    return Document(value, comments)


def extract(source: str, lang: str) -> list[Comment]:
    return [span.comment for span in parse(source.encode(), lang).comments]
