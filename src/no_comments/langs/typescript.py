import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Query, QueryCursor

from no_comments.langs import Comment, CommentSpan, SyntaxParseError, block_comment

_TS = Language(tree_sitter_typescript.language_typescript())
_TSX = Language(tree_sitter_typescript.language_tsx())
JAVASCRIPT_LANGUAGES = {"javascript", "javascript-module", "javascript-script"}
LANGUAGES = {"typescript": _TS, "tsx": _TSX, **dict.fromkeys(JAVASCRIPT_LANGUAGES, _TSX)}
_PARSERS = {language: Parser(language) for language in set(LANGUAGES.values())}
_COMMENT_NODES = ("comment", "html_comment")
_COMMENT_QUERY = "[" + " ".join(f"({name})" for name in _COMMENT_NODES) + "] @comment"
_QUERIES = {language: Query(language, _COMMENT_QUERY) for language in _PARSERS}
_MODULE_SYNTAX = Query(
    _TSX, '[(meta_property "import" "meta") (await_expression) (for_in_statement "await")] @module'
)
_FUNCTION_NODES = {
    "arrow_function", "function_expression", "function_declaration",
    "generator_function", "generator_function_declaration", "method_definition",
}
ANNEX_B_MARKERS = (b"<!--", b"-->")
_BARE_CR = re.compile(rb"\r(?!\n)")
_SEGMENT = re.compile(r"[ \t]+(?=//)(?!//(?:[a-zA-Z0-9-]+\.)+[a-zA-Z0-9-]+(?=[/:?#\s]|$))")
BIOME_PREFIX = "biome-ignore"
REFERENCE_PREFIX = "<reference"
_BIOME_SELECTOR = r"(?:format|(?:lint|assist|syntax)(?:/[\w-]+){0,2})(?:\([^\r\n()]+\))?"
_BIOME = re.compile(rf"{BIOME_PREFIX}(?:[ \t]+{_BIOME_SELECTOR})+[ \t]*:[ \t]*\S")
_ATTRIBUTE = re.compile(r"""([a-z-]+)[ \t]*=[ \t]*(?:"([^"\r\n]*)"|'([^'\r\n]*)')""")
_REFERENCE = re.compile(rf"{REFERENCE_PREFIX}(?:[ \t]+{_ATTRIBUTE.pattern})+[ \t]*/>")

_LINE_BREAK = re.compile(rb"[\r\n]|\xe2\x80[\xa8\xa9]")
_NO_LINE_BREAK_AFTER = {"return", "throw", "break", "continue", "yield", "async"}
_NO_LINE_BREAK_BEFORE = {"++", "--", "=>"}
Syntax = tuple[tuple[str, bytes], ...]
_OPTIONAL_COMMA_LISTS = {
    "arguments",
    "array",
    "array_pattern",
    "enum_body",
    "export_clause",
    "formal_parameters",
    "import_attribute",
    "named_imports",
    "object",
    "object_pattern",
    "object_type",
    "tuple_type",
    "type_arguments",
    "type_parameters",
}
_LINE_DIRECTIVE = re.compile(r"^///?\s*@(ts-check|ts-nocheck)(?=$|[\s:])", re.I)
_LINE_SUPPRESSION = re.compile(r"^///?\s*@(ts-expect-error|ts-ignore)")
_BLOCK_SUPPRESSION = re.compile(r"^[/*]*\s*@(ts-expect-error|ts-ignore)")
_JSX_PRAGMA = re.compile(r"@(jsx(?:Frag|ImportSource|Runtime)?)\s+\S+", re.I)
_TRIPLE_SLASH = re.compile(r"^///\s*<(reference|amd-dependency|amd-module)\s+[^\r\n]*?/>", re.I)
_PRAGMA_LABELS = {
    "jsxfrag": "jsxFrag",
    "jsximportsource": "jsxImportSource",
    "jsxruntime": "jsxRuntime",
}
_JSDOC_TAGS = {
    "arg", "argument", "augments", "callback", "class", "constructor", "deprecated",
    "enum", "extends", "implements", "import", "internal", "overload", "override",
    "param", "private", "prop", "property", "protected", "public", "readonly", "return",
    "returns", "satisfies", "template", "this", "type", "typedef",
}
_JSDOC_TAG = re.compile(r"[^\S\r\n]*\**[^\S\r\n]*@([A-Za-z][\w-]*)")


@dataclass(frozen=True)
class JSDocTarget:
    token: int
    leading: bool
    order: int


@dataclass(frozen=True)
class CompilerDirective:
    name: str
    start: int
    end: int
    text: str
    target: int | JSDocTarget | None = None

    @property
    def identity(self) -> tuple[str, int | JSDocTarget | None]:
        return self.text, self.target


class TypeScriptParseError(SyntaxParseError):
    pass


def _reference(text: str) -> bool:
    if not _REFERENCE.fullmatch(text):
        return False
    pairs = _ATTRIBUTE.findall(text)
    attrs = {name: double or single for name, double, single in pairs}
    if len(attrs) != len(pairs):
        return False
    if "preserve" in attrs and attrs.pop("preserve") not in {"true", "false"}:
        return False
    if "resolution-mode" in attrs and (
        "types" not in attrs or attrs.pop("resolution-mode") not in {"import", "require"}
    ):
        return False
    return len(attrs) == 1 and (
        any(attrs.get(name) for name in ("path", "types", "lib"))
        or attrs.get("no-default-lib") == "true"
    )


def is_directive(comment: Comment) -> bool:
    if comment.text.startswith("///"):
        return (
            comment.file_header and not comment.text.startswith("////") and _reference(comment.body)
        )
    return _BIOME.match(comment.body) is not None


def _jsdoc_tags(text: str) -> list[str]:
    if not text.startswith("/**"):
        return []
    return [
        match[1]
        for line in re.split(r"\r\n|[\r\n\u2028\u2029]", text[3:-2])
        if (match := _JSDOC_TAG.match(line)) and match[1] in _JSDOC_TAGS
    ]


def is_javascript_compiler_directive(comment: Comment) -> bool:
    if _jsdoc_tags(comment.text):
        return True
    if not comment.file_header:
        return False
    names, _ = _directive_names(comment.text, comment.file_header)
    return any(name == "@ts-check" or name.startswith("@jsx") for name in names)


def _line_comments(row: int, col: int, text: str, file_header: bool) -> list[Comment]:
    text = text.rstrip()
    markers = len(text) - len(text.lstrip("/"))
    body_start = len(text) - len(text[markers:].lstrip())
    body = text[body_start:]
    start = body_start
    if markers == 3 and (tag := _REFERENCE.match(body)):
        start += tag.end()
    starts = [0]
    if body.startswith(BIOME_PREFIX) or (markers == 3 and start > body_start):
        starts.extend(match.end() for match in _SEGMENT.finditer(text, start))
    ends = starts[1:] + [len(text)]
    return [
        Comment(
            row,
            col + offset,
            text[offset:end].rstrip(),
            content=text[offset:end].lstrip("/").strip(),
            file_header=file_header and offset == 0,
        )
        for offset, end in zip(starts, ends, strict=True)
    ]


def _unsupported_modifier(node: Node, data: bytes) -> Node | None:
    error = next((child for child in node.named_children if child.is_error), None)
    if error is None:
        return None
    text = data[error.start_byte : error.end_byte]
    on_right = (child for child in node.children if child.start_byte >= error.end_byte)
    following = next((child for child in on_right if child.type not in _COMMENT_NODES), None)
    if following is not None:
        if (
            node.type == "export_statement"
            and text == b"type"
            and following.type in {"*", "namespace_export"}
        ):
            return error
        if (
            node.type == "import_statement"
            and text == b"defer"
            and following.type == "import_clause"
            and any(c.type == "namespace_import" for c in following.named_children)
        ):
            return error
    return None


def _error_nodes(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(child for child in reversed(node.children) if child.has_error)


def _tokens(root: Node, *, enter_templates: bool = False) -> Iterator[Node]:
    literals = {"string", "regex", "jsx_text"}
    if not enter_templates:
        literals.add("template_string")
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in _COMMENT_NODES:
            continue
        if node.type in literals or not node.child_count:
            if not node.is_missing:
                yield node
        else:
            stack.extend(reversed(node.children))


def _attribute_end(tokens: list[Node], opening: int) -> int | None:
    depth = 0
    for i in range(opening, len(tokens)):
        token = tokens[i]
        if token.type == "{":
            depth += 1
        elif token.type == "}":
            depth -= 1
            if depth == 0:
                return token.end_byte
    return None


def _mask_attributes(parser: Parser, query: Query, clause: bytes) -> tuple[bytes, Syntax] | None:
    prefix = b'import "module" '
    root = parser.parse(prefix + clause + b";").root_node
    if root.has_error or len(root.named_children) != 1:
        return None
    statement = root.named_children[0]
    attribute = next((c for c in statement.named_children if c.type == "import_attribute"), None)
    if attribute is None:
        return None
    attributes = next((c for c in attribute.named_children if c.type == "object"), None)
    if attributes is None:
        return None
    for item in attributes.named_children:
        if item.type in _COMMENT_NODES:
            continue
        key, value = item.child_by_field_name("key"), item.child_by_field_name("value")
        if (
            item.type != "pair"
            or key is None
            or key.type not in {"property_identifier", "string"}
            or value is None
            or value.type != "string"
        ):
            return None
    masked = bytearray(re.sub(rb"[^\r\n]", b" ", clause))
    for comment in QueryCursor(query).captures(root).get("comment", []):
        start, end = comment.start_byte - len(prefix), comment.end_byte - len(prefix)
        masked[start:end] = clause[start:end]
    tokens = tuple(
        (token.type, clause[token.start_byte - len(prefix) : token.end_byte - len(prefix)])
        for token in _tokens(attribute)
        if not _optional_trailing_comma(token)
    )
    return bytes(masked), tokens


def _recover_attributes(
    root: Node, parser: Parser, query: Query, data: bytes, adjusted: bytearray
) -> dict[tuple[int, int], Syntax]:
    tokens = list(_tokens(root))
    sources = {}
    for i, (source, keyword, opening) in enumerate(
        zip(tokens, tokens[1:], tokens[2:], strict=False)
    ):
        if source.type != "string" or keyword.type != "with" or opening.type != "{":
            continue
        if keyword.parent is not None and keyword.parent.type == "import_attribute":
            continue
        end = _attribute_end(tokens, i + 2)
        if end is None:
            continue
        start = keyword.start_byte
        if (result := _mask_attributes(parser, query, data[start:end])) is not None:
            masked, syntax = result
            adjusted[start:end] = masked
            sources[(source.start_byte, source.end_byte)] = syntax
    return sources


def _is_module_source(root: Node, start: int, end: int) -> bool:
    node = root.descendant_for_byte_range(start, end)
    if node is None or (parent := node.parent) is None:
        return False
    return parent.type in {"import_statement", "export_statement"} and (
        parent.child_by_field_name("source") == node
    )


def _normalize_annex_b_breaks(data: bytes, language: Language, root: Node) -> bytes:
    if _BARE_CR.search(data) is None:
        return data
    adjusted = None
    for node in _comment_nodes(root, language):
        if node.type != "html_comment":
            continue
        for line in _BARE_CR.finditer(data, node.start_byte, node.end_byte + 1):
            if line.start() < node.end_byte:
                if adjusted is None:
                    adjusted = bytearray(data)
                adjusted[line.start()] = 10
    return data if adjusted is None else bytes(adjusted)


def _parse_tree(data: bytes, language: Language, extras: dict[int, Syntax]) -> Node:
    parser = _PARSERS[language]
    root = parser.parse(data).root_node
    normalized = _normalize_annex_b_breaks(data, language, root)
    if normalized is not data:
        data = normalized
        root = parser.parse(data).root_node
    if not root.has_error:
        return root
    adjusted = bytearray(data)
    sources = _recover_attributes(root, parser, _QUERIES[language], data, adjusted)
    if sources:
        root = parser.parse(bytes(adjusted)).root_node
    if root.has_error:
        changed = False
        for node in _error_nodes(root):
            if (token := _unsupported_modifier(node, data)) is not None:
                adjusted[token.start_byte : token.end_byte] = b" " * (
                    token.end_byte - token.start_byte
                )
                extras[node.start_byte] = (
                    ("module_modifier", data[token.start_byte : token.end_byte]),
                )
                changed = True
        if changed:
            root = parser.parse(bytes(adjusted)).root_node
    if root.has_error or not all(_is_module_source(root, *source) for source in sources):
        raise TypeScriptParseError("could not parse TypeScript or TSX with Tree-sitter")
    extras.update({end: syntax for (_, end), syntax in sources.items()})
    return root


def _at_top_level(node: Node) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type in _FUNCTION_NODES:
            return False
        parent = parent.parent
    return True


def _has_module_syntax(root: Node) -> bool:
    if any(node.type in {"import_statement", "export_statement"} for node in root.named_children):
        return True
    return any(
        node.type == "meta_property" or _at_top_level(node)
        for node in QueryCursor(_MODULE_SYNTAX).captures(root).get("module", [])
    )


def _parse(data: bytes, lang: str, extras: dict[int, Syntax]) -> Node:
    language = LANGUAGES[lang]
    root = _parse_tree(data, language, extras)
    if (
        lang in {"javascript", "javascript-module"}
        and any(marker in data for marker in ANNEX_B_MARKERS)
        and any(node.type == "html_comment" for node in _comment_nodes(root, language))
        and (lang == "javascript-module" or _has_module_syntax(root))
    ):
        raise TypeScriptParseError("HTML comments are not allowed in JavaScript modules")
    return root


def _empty_jsx(node: Node) -> bool:
    return (
        node.type == "jsx_expression"
        and node.parent is not None
        and node.parent.type == "jsx_element"
        and all(child.type in _COMMENT_NODES for child in node.named_children)
    )


def _header_end(root: Node) -> int:
    return next(
        (
            node.start_byte
            for node in root.named_children
            if node.type not in _COMMENT_NODES and node.type != "hash_bang_line"
        ),
        root.end_byte,
    )


def _comment_nodes(root: Node, language: Language) -> list[Node]:
    matches = QueryCursor(_QUERIES[language]).captures(root).get("comment", [])
    return sorted(matches, key=lambda node: node.start_byte)


def comment_spans(data: bytes, lang: str) -> list[CommentSpan]:
    language = LANGUAGES[lang]
    root = _parse(data, lang, {})
    starts = [0, *(match.end() for match in re.finditer(rb"\n", data))]
    header_end = _header_end(root)
    comments = []
    for node in _comment_nodes(root, language):
        row = bisect_right(starts, node.start_byte)
        col = len(data[starts[row - 1] : node.start_byte].decode()) + 1
        text = data[node.start_byte : node.end_byte].decode("utf-8")
        parent = node.parent
        wrapper = (
            (parent.start_byte, parent.end_byte)
            if parent is not None and _empty_jsx(parent)
            else None
        )
        if node.type == "html_comment":
            text = text.rstrip()
            marker = next(mark for mark in ANNEX_B_MARKERS if data.startswith(mark, node.start_byte))
            item = Comment(row, col, text, content=text[len(marker) :].strip())
            comments.append(
                CommentSpan(item, node.start_byte, node.start_byte + len(text.encode()), wrapper)
            )
        elif text.startswith("//"):
            for item in _line_comments(row, col, text, node.start_byte < header_end):
                start = node.start_byte + len(text[: item.col - col].encode())
                comments.append(CommentSpan(item, start, start + len(item.text.encode()), wrapper))
        else:
            item = block_comment(
                row,
                col,
                text,
                bisect_right(starts, node.end_byte),
                file_header=node.start_byte < header_end,
            )
            comments.append(CommentSpan(item, node.start_byte, node.end_byte, wrapper))
    return comments


def extract(source: str, lang: str = "typescript") -> list[Comment]:
    return [span.comment for span in comment_spans(source.encode(), lang)]


def _jsx_text(text: bytes) -> bytes:
    lines = re.split(rb"\r\n|[\r\n]", text)
    if len(lines) == 1:
        return lines[0]
    cleaned = [
        lines[0].rstrip(b" \t"),
        *(line.strip(b" \t") for line in lines[1:-1]),
        lines[-1].lstrip(b" \t"),
    ]
    return b" ".join(line for line in cleaned if line)


def _optional_trailing_comma(node: Node) -> bool:
    if node.type != "," or node.parent is None or node.parent.type not in _OPTIONAL_COMMA_LISTS:
        return False
    before, after = node.prev_sibling, node.next_sibling
    while before is not None and before.type in _COMMENT_NODES:
        before = before.prev_sibling
    while after is not None and after.type in _COMMENT_NODES:
        after = after.next_sibling
    return (
        before is not None
        and before.is_named
        and after is not None
        and after.type in {"]", "}", ")", ">"}
    )


def _directive_names(text: str, header: bool) -> tuple[list[str], bool]:
    if text.startswith("//"):
        if match := _LINE_SUPPRESSION.match(text):
            return [f"@{match[1]}"], True
        if header:
            if match := _LINE_DIRECTIVE.match(text):
                return [f"@{match[1].lower()}"], False
            if match := _TRIPLE_SLASH.match(text):
                return [f"/// <{match[1].lower()}>"], False
    elif text.startswith("/*"):
        last_line = re.split(r"[\r\n\u2028\u2029]", text)[-1]
        if match := _BLOCK_SUPPRESSION.match(last_line):
            return [f"@{match[1]}"], True
        if header:
            labels = [tag.lower() for tag in _JSX_PRAGMA.findall(text[:-2])]
            return [f"@{_PRAGMA_LABELS.get(tag, tag)}" for tag in labels], False
    return [], False


def _suppression_target(data: bytes, end: int, token_offsets: list[int]) -> int:
    newline = _LINE_BREAK.search(data, end)
    if newline is None:
        return -1
    start = newline.end()
    for line in _LINE_BREAK.finditer(data, start):
        content = data[start : line.start()].decode().strip()
        if content and not content.startswith("//"):
            break
        start = line.end()
    if data[start:].lstrip().startswith(b"/*"):
        return -1
    target = bisect_left(token_offsets, start)
    return target if target < len(token_offsets) else -1


def _leading_jsdoc(
    data: bytes, start: int, previous_end: int, comments: list[Node], comment_ends: list[int]
) -> bool:
    for i in range(bisect_right(comment_ends, previous_end), len(comments)):
        node = comments[i]
        if node.start_byte >= start:
            break
        if _LINE_BREAK.search(data, previous_end, node.start_byte):
            return True
        previous_end = node.end_byte
    return _LINE_BREAK.search(data, previous_end, start) is not None


def _jsdoc_directives(data: bytes, root: Node, comments: list[Node]) -> list[CompilerDirective]:
    typed = []
    for node in comments:
        raw = data[node.start_byte : node.end_byte].decode()
        if tags := _jsdoc_tags(raw):
            typed.append((node, raw, tags))
    if not typed:
        return []
    tokens = [
        token for token in _tokens(root, enter_templates=True) if not _optional_trailing_comma(token)
    ]
    offsets = [token.start_byte for token in tokens]
    comment_ends = [node.end_byte for node in comments]
    directives = []
    last_index = -1
    order = 0
    for node, raw, tags in typed:
        index = bisect_left(offsets, node.end_byte)
        leading = index == 0 or _leading_jsdoc(
            data, node.start_byte, tokens[index - 1].end_byte, comments, comment_ends
        )
        order = order + 1 if index == last_index else 0
        last_index = index
        target = JSDocTarget(index, leading, order)
        directives.extend(
            CompilerDirective(f"JSDoc @{tag}", node.start_byte, node.end_byte, raw, target)
            for tag in dict.fromkeys(tags)
        )
    return directives


def compiler_directives(source: str, lang: str) -> list[CompilerDirective]:
    data = source.encode()
    language = LANGUAGES[lang]
    root = _parse(data, lang, {})
    header_end = _header_end(root)
    directives = []
    token_offsets: list[int] | None = None
    comments = _comment_nodes(root, language)
    for node in comments:
        raw = data[node.start_byte : node.end_byte].decode()
        names, suppression = _directive_names(raw, node.start_byte < header_end)
        if names and (triple := _TRIPLE_SLASH.match(raw)):
            raw = triple[0]
        target = None
        if suppression:
            if token_offsets is None:
                token_offsets = [
                    t.start_byte for t in _tokens(root) if not _optional_trailing_comma(t)
                ]
            target = _suppression_target(data, node.end_byte, token_offsets)
        directives.extend(
            CompilerDirective(
                name, node.start_byte, node.start_byte + len(raw.encode()), raw.rstrip(), target
            )
            for name in names
        )
    if lang in JAVASCRIPT_LANGUAGES:
        directives.extend(_jsdoc_directives(data, root, comments))
    return directives


def changed_directives(
    before: list[CompilerDirective], after: list[CompilerDirective]
) -> list[str]:
    names = dict.fromkeys(d.name for d in (*before, *after))
    changed = [
        name
        for name in names
        if [d.identity for d in before if d.name == name]
        != [d.identity for d in after if d.name == name]
    ]
    switches = {"@ts-check", "@ts-nocheck"}
    prior = [d.name for d in before if d.name in switches]
    current = [d.name for d in after if d.name in switches]
    if not changed and prior != current:
        return list(dict.fromkeys(prior + current))
    return changed


def _normalize_comment_breaks(data: bytes, language: Language, root: Node) -> bytes:
    adjusted: bytearray | None = None
    for node in _comment_nodes(root, language):
        start, end = node.start_byte, node.end_byte
        if data[start : start + 2] == b"/*" and (line := _LINE_BREAK.search(data, start, end)):
            if adjusted is None:
                adjusted = bytearray(data)
            adjusted[start:end] = b" " * (end - start)
            adjusted[line.start()] = 10
    return data if adjusted is None else bytes(adjusted)


def code_signature(source: str, lang: str) -> Syntax:
    data = source.encode()
    extras: dict[int, Syntax] = {}
    language = LANGUAGES[lang]
    root = _parse(data, lang, extras)
    normalized = _normalize_comment_breaks(data, language, root)
    if normalized is not data:
        data = normalized
        extras.clear()
        root = _parse(data, lang, extras)
    result: list[tuple[str, bytes]] = []
    previous: Node | None = None
    stack: list[tuple[Node, bool]] = [(root, False)]
    while stack:
        node, end = stack.pop()
        if node.type in _COMMENT_NODES or _empty_jsx(node) or _optional_trailing_comma(node):
            continue
        if node.type == "jsx_text":
            if text := _jsx_text(data[node.start_byte : node.end_byte]):
                result.append(("jsx_text", text))
            previous = None
            continue
        if end:
            result.append(("end", b""))
        elif node.type == "import_attribute":
            result.extend(
                (t.type, data[t.start_byte : t.end_byte])
                for t in _tokens(node)
                if not _optional_trailing_comma(t)
            )
        elif node.type != "program" and (not node.child_count or node.type in {"string", "regex"}):
            if (
                previous is not None
                and (previous.type in _NO_LINE_BREAK_AFTER or node.type in _NO_LINE_BREAK_BEFORE)
                and _LINE_BREAK.search(data, previous.end_byte, node.start_byte)
            ):
                result.append(("restricted_line_break", b""))
            previous = node
            result.append((node.type, data[node.start_byte : node.end_byte]))
            if node.type == "string":
                result.extend(extras.get(node.end_byte, ()))
        else:
            result.append((node.type, b""))
            if node.type in {"import_statement", "export_statement"}:
                result.extend(extras.get(node.start_byte, ()))
            stack.append((node, True))
            stack.extend((child, False) for child in reversed(node.children))
    return tuple(result)
