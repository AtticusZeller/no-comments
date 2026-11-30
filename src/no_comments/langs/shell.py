import re

import tree_sitter_bash
from tree_sitter import Language, Node, Parser

from no_comments.langs import Comment, ParseError, comment_segments

_PARSER = Parser(Language(tree_sitter_bash.language()))
_REMAINING_HEREDOC = re.compile(
    rb"(?:[ \t]|\\\n)*[0-9]*<<(-?)[ \t]*(['\"]?)([A-Za-z0-9_]+)\2(?=[ \t\\]|$)"
)


def _comment_nodes(root: Node) -> list[Node]:
    found: list[Node] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "comment":
            found.append(node)
        stack.extend(node.children)
    return sorted(found, key=lambda n: n.start_byte)


def ends_with_escape(text: str) -> bool:
    return (len(text) - len(text.rstrip("\\"))) % 2 == 1


def separator_start(prefix: str) -> int:
    end = len(prefix.rstrip(" \t"))
    if end < len(prefix) and ends_with_escape(prefix[:end]):
        return end + 1
    return end


def statement_starts(source: str) -> dict[int, int]:
    root = _PARSER.parse(source.encode("utf-8")).root_node
    comments = _comment_nodes(root)
    comment_rows = {comment.start_point.row for comment in comments}
    continuations: dict[int, int] = {}
    for row, line in enumerate(source.split("\n")):
        if row not in comment_rows and ends_with_escape(line):
            continuations[row + 1] = continuations.get(row, row)
    starts = dict(continuations)
    for comment in comments:
        row = comment.start_point.row
        parent = comment.parent
        outer = parent.parent if parent is not None else None
        if (
            parent is not None
            and parent.type.endswith("_redirect")
            and outer is not None
            and outer.type == "redirected_statement"
        ):
            starts[row] = continuations.get(outer.start_point.row, outer.start_point.row)
            continue
        prior = comment.prev_named_sibling
        target = row
        if prior is not None and prior.type != "comment" and prior.end_point.row == row:
            target = prior.start_point.row
        elif parent is not None and parent != root:
            target = parent.start_point.row
        starts[row] = continuations.get(target, target)
    return starts


def _remaining_heredoc_row(header: bytes, lines: list[str], row: int) -> int:
    pos = 0
    while pos < len(header):
        match = _REMAINING_HEREDOC.match(header, pos)
        if match is None:
            return len(lines) - 1
        tabs, quoted, delimiter = match.groups()
        for candidate in range(row + 1, len(lines)):
            text = lines[candidate].encode()
            if tabs:
                text = text.lstrip(b"\t")
            if text == delimiter and (quoted or not ends_with_escape(lines[candidate - 1])):
                row = candidate
                break
        else:
            return len(lines) - 1
        pos = match.end()
    return row


def _last_heredoc_row(node: Node, data: bytes, lines: list[str]) -> int:
    start = next((child for child in node.children if child.type == "heredoc_start"), None)
    end = next((child for child in node.children if child.type == "heredoc_end"), None)
    if start is None or end is None or end.is_missing:
        return len(lines) - 1
    row, col = end.start_point
    prefix = data[end.start_byte - col : end.start_byte]
    if any(child.type == "<<-" for child in node.children):
        prefix = prefix.lstrip(b"\t")
    if (
        prefix
        or end.end_point.column != len(lines[row].encode())
        or (row > node.start_point.row + 1 and ends_with_escape(lines[row - 1]))
    ):
        raise ParseError("cannot safely compare Shell comments near a heredoc terminator")
    header = [
        child
        for child in node.children
        if start.end_byte <= child.start_byte < end.start_byte
        and child.type not in {"heredoc_body", "comment"}
    ]
    if not any(child.has_error for child in header):
        return row
    return _remaining_heredoc_row(data[start.end_byte : header[-1].end_byte], lines, row)


def _check_comparison_context(root: Node, data: bytes, lines: list[str]) -> dict[int, int]:
    heredocs: dict[int, int] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        start, end = node.start_byte, node.end_byte
        if (
            node.type == "subshell"
            and start > 0
            and data[start - 1] in b"@+?!*"
            and data[end : end + 1] == b"#"
        ):
            raise ParseError("cannot safely compare Shell comments next to an extended glob")
        if node.type == "heredoc_redirect":
            row = node.start_point.row
            heredocs[row] = max(heredocs.get(row, row), _last_heredoc_row(node, data, lines))
        stack.extend(node.children)
    return heredocs


def _inside_backticks(node: Node, data: bytes) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type == "command_substitution" and data[parent.start_byte] == ord("`"):
            return True
        parent = parent.parent
    return False


def code_lines(source: str) -> list[tuple[str, int]]:
    data = source.encode("utf-8")
    lines = source.split("\n")
    root = _PARSER.parse(data).root_node
    heredocs = _check_comparison_context(root, data, lines)
    comment_cols = {
        node.start_point.row: node.start_point.column
        for node in _comment_nodes(root)
        if not _inside_backticks(node, data)
    }
    code = []
    continued = False
    heredoc_end = -1
    for row, raw in enumerate(lines):
        heredoc_end = max(heredoc_end, heredocs.get(row, -1))
        if row <= heredoc_end:
            code.append((raw + ("\n" if row + 1 < len(lines) else ""), 0))
            continued = False
            continue
        col = comment_cols.get(row)
        if continued and col == 0:
            prefix = lines[row - 1][:-1]
            if separator_start(prefix) == len(prefix):
                col = None
        line = raw if col is None else raw.encode()[:col].decode()
        comment_cr = 0 if col is None else len(raw) - len(raw.rstrip("\r"))
        if line.strip(" \t") or continued or comment_cr:
            code.append((line[: separator_start(line)], comment_cr))
        continued = col is None and ends_with_escape(raw)
    return code


def extract(source: str) -> list[Comment]:
    data = source.encode("utf-8")
    lines = data.split(b"\n")
    comments = []
    for node in _comment_nodes(_PARSER.parse(data).root_node):
        row, byte_col = node.start_point
        col = len(lines[row][:byte_col].decode("utf-8")) + 1
        text = data[node.start_byte : node.end_byte].decode("utf-8")
        comments += comment_segments(row + 1, col, text)
    return comments
