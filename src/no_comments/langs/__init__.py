import re
from dataclasses import dataclass, field
from enum import Enum

_MARKERS = re.compile(r"^[#\s]+")
_SEGMENT = re.compile(r"(?:\s{2,}|\s(?=#\s))(?=#)")
_BLOCK_MARGIN = re.compile(r"^[ \t]*\* ?", re.MULTILINE)
DeclarationIdentity = tuple[str, tuple[bytes, ...]]


class Kind(Enum):
    COMMENT = "comment"
    DOCSTRING = "docstring"


@dataclass(frozen=True)
class Comment:
    line: int
    col: int
    text: str
    kind: Kind = Kind.COMMENT
    content: str | None = None
    end_line: int = 0
    file_header: bool = False
    git_lines: range | None = field(default=None, compare=False)
    declaration: DeclarationIdentity | None = field(default=None, compare=False)

    @property
    def diff_lines(self) -> range:
        return self.git_lines if self.git_lines is not None else self.lines

    @property
    def body(self) -> str:
        if self.content is not None:
            return self.content
        return _MARKERS.sub("", self.text).rstrip()

    @property
    def lines(self) -> range:
        return range(self.line, max(self.line, self.end_line) + 1)

    @property
    def key(self) -> tuple[Kind, str]:
        return self.kind, self.body


@dataclass(frozen=True)
class CommentSpan:
    comment: Comment
    start: int
    end: int
    wrapper: tuple[int, int] | None = None


def block_comment(
    line: int, col: int, text: str, end_line: int, *, file_header: bool = False
) -> Comment:
    body = _BLOCK_MARGIN.sub("", text[2:-2])
    content = "\n".join(row.strip() for row in body.splitlines()).strip()
    return Comment(line, col, text, content=content, end_line=end_line, file_header=file_header)


def comment_segments(line: int, col: int, text: str) -> list[Comment]:
    starts = [0]
    for match in _SEGMENT.finditer(text):
        if _MARKERS.fullmatch(text[starts[-1] : match.start()]) is None:
            starts.append(match.end())
    ends = starts[1:] + [len(text)]
    return [
        Comment(line, col + start, text[start:end].rstrip())
        for start, end in zip(starts, ends, strict=True)
    ]


class ParseError(Exception):
    pass


class SyntaxParseError(ParseError):
    pass
