import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, replace

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Query, QueryCursor

from no_comments.langs import Comment, CommentSpan, DeclarationIdentity, SyntaxParseError, block_comment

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
_POSTFIX_QUERIES = {
    language: Query(language, '(update_expression argument: (_) @argument operator: ["++" "--"] @operator) @update')
    for language in _PARSERS
}
_SEGMENT = re.compile(r"[ \t]+(?=//)(?!//(?:[a-zA-Z0-9-]+\.)+[a-zA-Z0-9-]+(?=[/:?#\s]|$))")
BIOME_PREFIX = "biome-ignore"
REFERENCE_PREFIX = "<reference"
_BIOME_SELECTOR = r"(?:format|(?:lint|assist|syntax)(?:/[\w-]+){0,2})(?:\([^\r\n()]+\))?"
_BIOME = re.compile(rf"{BIOME_PREFIX}(?:[ \t]+{_BIOME_SELECTOR})+[ \t]*:[ \t]*\S")
_ATTRIBUTE = re.compile(r"""([a-z-]+)[ \t]*=[ \t]*(?:"([^"\r\n]*)"|'([^'\r\n]*)')""")
_REFERENCE = re.compile(rf"{REFERENCE_PREFIX}(?:[ \t]+{_ATTRIBUTE.pattern})+[ \t]*/>")

LINE_BREAK = re.compile(rb"\r\n|[\r\n]|\xe2\x80[\xa8\xa9]")
_TS_WHITESPACE = "\t\n\v\f\r \xa0\u1680" + "".join(map(chr, range(0x2000, 0x200B))) + "\u2028\u2029\u202f\u205f\u3000\ufeff"
_SPACE_CHARS = re.escape(_TS_WHITESPACE)
_SPACE = rf"[{_SPACE_CHARS}]"
_NONSPACE = rf"[^{_SPACE_CHARS}]"
_TEXT_LINE_END = r"\r\n\u2028\u2029"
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
    "type_parameters",
}
_LINE_DIRECTIVE = re.compile(rf"^///?{_SPACE}*@(ts-check|ts-nocheck)(?=$|{_SPACE}|:)", re.IGNORECASE)
_LINE_SUPPRESSION = re.compile(rf"^///?{_SPACE}*@(ts-expect-error|ts-ignore)")
_BLOCK_SUPPRESSION = re.compile(rf"^(?:/|\*)*{_SPACE}*@(ts-expect-error|ts-ignore)")
_JSX_PRAGMA = re.compile(rf"@(jsx(?:Frag|ImportSource)?){_SPACE}+{_NONSPACE}+", re.IGNORECASE)
_MULTILINE_PRAGMA = re.compile(
    rf"@({_NONSPACE}+)({_SPACE}+(?:{_NONSPACE}[^{_TEXT_LINE_END}]*)?)?(?=[{_TEXT_LINE_END}]|$)"
)
_PRAGMA_ARGUMENT = re.compile(rf"{_NONSPACE}+")
_TRIPLE_SLASH = re.compile(
    rf"^///{_SPACE}*<(reference|amd-dependency|amd-module){_SPACE}+[^{_TEXT_LINE_END}]*?/>",
    re.IGNORECASE,
)
_PRAGMA_LABELS = {
    "jsxfrag": "jsxFrag",
    "jsximportsource": "jsxImportSource",
}


@dataclass(frozen=True)
class JSDocTarget:
    token: int
    trivia: bytes


@dataclass(frozen=True)
class TokenCoverage:
    first: int
    last: int
    first_offset: int
    last_offset: int


@dataclass(frozen=True)
class CompilerDirective:
    name: str
    start: int
    end: int
    text: str
    target: TokenCoverage | JSDocTarget | None = None

    @property
    def identity(self) -> tuple[str, TokenCoverage | JSDocTarget | None]:
        return self.text, self.target


@dataclass(frozen=True)
class _RecoveredToken:
    type: str
    text: bytes
    start_byte: int
    end_byte: int


_Recovered = tuple[_RecoveredToken, ...]


@dataclass(frozen=True)
class _Parsed:
    root: Node
    extras: dict[int, _Recovered]
    hidden_comments: list[Node]

    def comments(self, language: Language) -> list[Node]:
        found = QueryCursor(_QUERIES[language]).captures(self.root).get("comment", [])
        return sorted([*found, *self.hidden_comments], key=lambda node: node.start_byte)

    def tokens(self) -> Iterator[Node | _RecoveredToken]:
        tokens = _tokens(self.root, opaque_templates=False)
        if not self.extras:
            yield from tokens
        else:
            recovered = [token for group in self.extras.values() for token in group]
            yield from sorted([*tokens, *recovered], key=lambda token: token.start_byte)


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


def _protected_jsdoc(text: str) -> bool:
    return text.startswith("/**") and ("@" in text or "\\" in text)


def is_javascript_compiler_directive(comment: Comment) -> bool:
    if _protected_jsdoc(comment.text):
        return True
    if not comment.file_header:
        return False
    if comment.text.startswith("/*") and any(_jsx_runtime(comment.text)):
        return True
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


def _tokens(root: Node, *, opaque_templates: bool = True) -> Iterator[Node]:
    opaque = {"string", "regex", "jsx_text"}
    if opaque_templates:
        opaque.add("template_string")
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in _COMMENT_NODES:
            continue
        if node.type in opaque or not node.child_count:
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


def _mask_attributes(
    parser: Parser, query: Query, data: bytes, start: int, end: int
) -> tuple[bytes, _Recovered] | None:
    prefix = b'import "module" '
    clause = data[start:end]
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
    masked = bytearray(b" " * len(clause))
    for line_break in LINE_BREAK.finditer(clause):
        masked[line_break.start() : line_break.end()] = line_break[0]
    for comment in QueryCursor(query).captures(root).get("comment", []):
        left, right = comment.start_byte - len(prefix), comment.end_byte - len(prefix)
        masked[left:right] = clause[left:right]
    offset = start - len(prefix)
    tokens = tuple(
        _RecoveredToken(
            token.type,
            data[offset + token.start_byte : offset + token.end_byte],
            offset + token.start_byte,
            offset + token.end_byte,
        )
        for token in _tokens(attribute)
        if not _optional_trailing_comma(token)
    )
    return bytes(masked), tokens


def _recover_attributes(
    root: Node, parser: Parser, query: Query, data: bytes, adjusted: bytearray
) -> dict[tuple[int, int], tuple[int, _Recovered]]:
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
        if (result := _mask_attributes(parser, query, data, start, end)) is not None:
            masked, syntax = result
            adjusted[start:end] = masked
            sources[(source.start_byte, source.end_byte)] = (start, syntax)
    return sources


def _attribute_context(root: Node, data: bytes, start: int, end: int, keyword: int) -> bool:
    node = root.descendant_for_byte_range(start, end)
    if node is None or (parent := node.parent) is None:
        return False
    if parent.child_by_field_name("source") != node:
        return False
    return parent.type == "import_statement" or (
        parent.type == "export_statement" and LINE_BREAK.search(data, end, keyword) is None
    )


def _line_break_trivia(trivia: bytes) -> bytes:
    masked = bytearray(b" " * len(trivia))
    for line_break in LINE_BREAK.finditer(trivia):
        masked[line_break.end() - 1] = 10
    return bytes(masked)


def _recover_postfix_breaks(
    root: Node, language: Language, data: bytes, adjusted: bytearray | None
) -> tuple[bytearray | None, list[Node]]:
    hidden = []
    changed = False
    for _, captures in QueryCursor(_POSTFIX_QUERIES[language]).matches(root):
        start = captures["argument"][0].end_byte
        end = captures["operator"][0].start_byte
        if start >= end or LINE_BREAK.search(data, start, end) is None:
            continue
        trivia = [child for child in captures["update"][0].children if start <= child.start_byte < end]
        if any(child.type not in _COMMENT_NODES for child in trivia):
            continue
        if adjusted is None:
            adjusted = bytearray(data)
        adjusted[start:end] = _line_break_trivia(data[start:end])
        hidden.extend(trivia)
        changed = True
    return (adjusted if changed else None), hidden


def _parse_modules(
    root: Node, language: Language, data: bytes, adjusted: bytearray
) -> tuple[Node, dict[int, _Recovered]]:
    parser = _PARSERS[language]
    sources = _recover_attributes(root, parser, _QUERIES[language], data, adjusted)
    if sources:
        root = parser.parse(bytes(adjusted)).root_node
    extras = {end: syntax for (_, end), (_, syntax) in sources.items()}
    if root.has_error:
        changed = False
        for node in _error_nodes(root):
            if (token := _unsupported_modifier(node, data)) is not None:
                adjusted[token.start_byte : token.end_byte] = b" " * (
                    token.end_byte - token.start_byte
                )
                extras[node.start_byte] = (
                    _RecoveredToken(
                        "module_modifier",
                        data[token.start_byte : token.end_byte],
                        token.start_byte,
                        token.end_byte,
                    ),
                )
                changed = True
        if changed:
            root = parser.parse(bytes(adjusted)).root_node
    if not all(
        _attribute_context(root, data, start, end, keyword)
        for (start, end), (keyword, _) in sources.items()
    ):
        raise TypeScriptParseError("could not parse TypeScript or TSX with Tree-sitter")
    return root, extras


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


def _parse(data: bytes, lang: str) -> _Parsed:
    language = LANGUAGES[lang]
    parser = _PARSERS[language]
    root = parser.parse(data).root_node
    normalized = _normalize_annex_b_breaks(data, language, root)
    if normalized is not data:
        data = normalized
        root = parser.parse(data).root_node
    adjusted = None
    extras: dict[int, _Recovered] = {}
    if root.has_error:
        adjusted = bytearray(data)
        root, extras = _parse_modules(root, language, data, adjusted)
    projected, hidden = _recover_postfix_breaks(root, language, data, adjusted)
    if projected is not None:
        root = parser.parse(bytes(projected)).root_node
    if root.has_error:
        raise TypeScriptParseError("could not parse TypeScript or TSX with Tree-sitter")
    parsed = _Parsed(root, extras, hidden)
    if (
        lang in {"javascript", "javascript-module"}
        and any(marker in data for marker in ANNEX_B_MARKERS)
        and any(node.type == "html_comment" for node in parsed.comments(language))
        and (lang == "javascript-module" or _has_module_syntax(root))
    ):
        raise TypeScriptParseError("HTML comments are not allowed in JavaScript modules")
    return parsed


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


def _line_starts(data: bytes) -> list[int]:
    return [0, *(m.end() for m in LINE_BREAK.finditer(data))]


_VARIABLE_DECLARATIONS = {"lexical_declaration", "variable_declaration", "variable_declarator"}
_NAMED_DECLARATIONS = {
    "abstract_class_declaration": "class",
    "class_declaration": "class",
    "function_declaration": "function",
    "function_signature": "function",
    "generator_function_declaration": "function",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}


def _named_identity(kind: str, names: list[Node | None], data: bytes) -> DeclarationIdentity | None:
    identifiers = []
    for name in names:
        if name is None or name.type not in {"identifier", "type_identifier", "default"}:
            return None
        identifiers.append(data[name.start_byte : name.end_byte])
    return (kind, tuple(sorted(identifiers))) if identifiers else None


def _declaration_identity(node: Node, data: bytes) -> DeclarationIdentity | None:
    if node.type == "export_statement":
        if declaration := node.child_by_field_name("declaration"):
            return _declaration_identity(declaration, data)
        for child in node.named_children:
            if child.type == "export_clause":
                return _named_identity(
                    "export",
                    [
                        specifier.child_by_field_name("alias") or specifier.child_by_field_name("name")
                        for specifier in child.named_children
                        if specifier.type == "export_specifier"
                    ],
                    data,
                )
            if child.type == "namespace_export":
                return _named_identity(
                    "export", [n for n in child.named_children if n.type not in _COMMENT_NODES], data
                )
    if node.type == "ambient_declaration":
        declaration = next((n for n in node.named_children if n.type not in _COMMENT_NODES), None)
        return _declaration_identity(declaration, data) if declaration is not None else None
    if node.type in _VARIABLE_DECLARATIONS:
        declarations = (
            [node] if node.type == "variable_declarator"
            else [n for n in node.named_children if n.type == "variable_declarator"]
        )
        return _named_identity("variable", [n.child_by_field_name("name") for n in declarations], data)
    if kind := _NAMED_DECLARATIONS.get(node.type):
        return _named_identity(kind, [node.child_by_field_name("name")], data)
    return None


def _trailing_declaration(node: Node, line_start: int) -> Node | None:
    preceding = node.prev_sibling
    while preceding is not None and preceding.type in _COMMENT_NODES:
        preceding = preceding.prev_sibling
    parent = node.parent
    if preceding is None or preceding.end_byte <= line_start or parent is None:
        return None
    if parent.type in _NAMED_DECLARATIONS:
        return parent
    owner = parent.parent
    if preceding.type == "}" and owner is not None and owner.child_by_field_name("body") == parent:
        return owner
    return None


def _comment_declaration(node: Node, line_start: int, data: bytes) -> DeclarationIdentity | None:
    sibling = node.prev_named_sibling
    while sibling is not None and sibling.type in _COMMENT_NODES:
        sibling = sibling.prev_named_sibling
    parent = node.parent
    if parent is None:
        return None
    if parent.type in _VARIABLE_DECLARATIONS:
        return _declaration_identity(parent, data)
    if (
        sibling is not None
        and sibling.end_byte > line_start
        and (identity := _declaration_identity(sibling, data)) is not None
    ):
        return identity
    declaration = _trailing_declaration(node, line_start)
    return _declaration_identity(declaration, data) if declaration is not None else None


def comment_spans(data: bytes, lang: str) -> list[CommentSpan]:
    language = LANGUAGES[lang]
    parsed = _parse(data, lang)
    line_starts = _line_starts(data)
    git_starts = [0, *(m.end() for m in re.finditer(rb"\n", data))]
    header_end = _header_end(parsed.root)
    comments = []
    for node in parsed.comments(language):
        start, end = node.start_byte, node.end_byte
        line = bisect_right(line_starts, start)
        line_end = bisect_right(line_starts, end - 1)
        line_start = line_starts[line - 1]
        col = len(data[line_start:start].decode()) + 1
        declaration = _comment_declaration(node, line_start, data)
        git_lines = range(bisect_right(git_starts, start), bisect_right(git_starts, end - 1) + 1)
        text = data[start:end].decode()
        parent = node.parent
        wrapper = (
            (parent.start_byte, parent.end_byte)
            if parent is not None and _empty_jsx(parent)
            else None
        )
        if node.type == "html_comment":
            text = text.rstrip()
            marker = next(mark for mark in ANNEX_B_MARKERS if data.startswith(mark, start))
            item = Comment(line, col, text, content=text[len(marker) :].strip(), git_lines=git_lines)
            comments.append(
                CommentSpan(item, start, start + len(text.encode()), wrapper)
            )
        elif text.startswith("//"):
            for item in _line_comments(line, col, text, start < header_end):
                offset = start + len(text[: item.col - col].encode())
                item = replace(item, git_lines=git_lines, declaration=declaration)
                comments.append(CommentSpan(item, offset, offset + len(item.text.encode()), wrapper))
        else:
            item = block_comment(line, col, text, line_end, file_header=start < header_end)
            item = replace(item, git_lines=git_lines, declaration=declaration)
            comments.append(CommentSpan(item, start, end, wrapper))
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
    parent = node.parent
    if node.type != "," or parent is None or parent.type not in _OPTIONAL_COMMA_LISTS:
        return False
    if parent.type == "arguments" and parent.parent is not None:
        callee = parent.parent.child_by_field_name("function")
        if callee is not None and callee.type == "import":
            return False
    before, after = node.prev_sibling, node.next_sibling
    while before is not None and before.type in _COMMENT_NODES:
        before = before.prev_sibling
    while after is not None and after.type in _COMMENT_NODES:
        after = after.next_sibling
    if before is None or not before.is_named or after is None or after.type not in {"]", "}", ")", ">"}:
        return False
    if parent.type == "formal_parameters":
        pattern = before.child_by_field_name("pattern")
        return pattern is None or pattern.type != "rest_pattern"
    return before.type != "rest_pattern"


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
        last_line = re.split(rf"[{_TEXT_LINE_END}]", text)[-1].lstrip(_TS_WHITESPACE)
        if match := _BLOCK_SUPPRESSION.match(last_line):
            return [f"@{match[1]}"], True
        if header:
            labels = [tag.lower() for tag in _JSX_PRAGMA.findall(text[:-2])]
            return [f"@{_PRAGMA_LABELS.get(tag, tag)}" for tag in labels], False
    return [], False


def _jsx_runtime(text: str) -> Iterator[str]:
    for match in _MULTILINE_PRAGMA.finditer(text):
        if match[1].lower() == "jsxruntime":
            if match[2] is None:
                yield ""
            elif argument := _PRAGMA_ARGUMENT.search(match[2]):
                yield argument[0]


def _suppression_target(
    data: bytes,
    row: int,
    line_starts: list[int],
    directive_rows: dict[int, CompilerDirective],
    token_starts: list[int],
    token_ends: list[int],
) -> TokenCoverage | None:
    for target in range(row + 1, len(line_starts)):
        start = line_starts[target]
        end = line_starts[target + 1] if target + 1 < len(line_starts) else len(data)
        content = data[start:end].decode().strip(_TS_WHITESPACE)
        if content and not content.startswith("//"):
            first = bisect_right(token_ends, start)
            stop = bisect_left(token_starts, end, lo=first)
            if first == stop:
                return None
            last = stop - 1
            return TokenCoverage(
                first,
                last,
                max(0, start - token_starts[first]),
                min(end, token_ends[last]) - token_starts[last],
            )
        if target in directive_rows:
            break
    return None


def _jsdoc_directives(data: bytes, root: Node, comments: list[Node]) -> list[CompilerDirective]:
    typed = []
    for node in comments:
        raw = data[node.start_byte : node.end_byte].decode()
        if _protected_jsdoc(raw):
            typed.append((node, raw))
    if not typed:
        return []
    tokens = list(_tokens(root, opaque_templates=False))
    offsets = [token.start_byte for token in tokens]
    directives = []
    for node, raw in typed:
        index = bisect_left(offsets, node.end_byte)
        previous_end = tokens[index - 1].end_byte if index else 0
        next_start = offsets[index] if index < len(offsets) else len(data)
        target = JSDocTarget(index, data[previous_end:next_start])
        directives.append(CompilerDirective("JSDoc", node.start_byte, node.end_byte, raw, target))
    return directives


def compiler_directives(source: str, lang: str) -> list[CompilerDirective]:
    data = source.encode()
    language = LANGUAGES[lang]
    parsed = _parse(data, lang)
    header_end = _header_end(parsed.root)
    directives: list[CompilerDirective] = []
    suppressions: list[CompilerDirective] = []
    runtime = None
    comments = parsed.comments(language)
    for node in comments:
        start, end = node.start_byte, node.end_byte
        raw = data[start:end].decode()
        header = start < header_end
        names, suppression = _directive_names(raw, header)
        if names and (triple := _TRIPLE_SLASH.match(raw)):
            raw = triple[0]
            end = start + len(raw.encode())
        destination = suppressions if suppression else directives
        destination.extend(
            CompilerDirective(name, start, end, raw.rstrip(_TS_WHITESPACE)) for name in names
        )
        if header and raw.startswith("/*"):
            for value in _jsx_runtime(raw):
                runtime = (
                    CompilerDirective("@jsxRuntime", start, end, raw.rstrip())
                    if value in {"classic", "automatic"}
                    else None
                )
    if lang in JAVASCRIPT_LANGUAGES:
        directives.extend(_jsdoc_directives(data, parsed.root, comments))
    if runtime is not None:
        directives.append(runtime)
    if suppressions:
        line_starts = _line_starts(data)
        directive_rows = {
            bisect_right(line_starts, directive.end) - 1: directive
            for directive in suppressions
        }
        tokens = [
            token
            for token in parsed.tokens()
            if not isinstance(token, Node) or not _optional_trailing_comma(token)
        ]
        token_starts = [token.start_byte for token in tokens]
        token_ends = [token.end_byte for token in tokens]
        for row, directive in directive_rows.items():
            target = _suppression_target(data, row, line_starts, directive_rows, token_starts, token_ends)
            directives.append(replace(directive, target=target))
    return sorted(directives, key=lambda directive: directive.start)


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


def _normalize_comment_breaks(data: bytes, comments: list[Node]) -> bytes:
    adjusted: bytearray | None = None
    for node in comments:
        start, end = node.start_byte, node.end_byte
        if data[start : start + 2] == b"/*" and LINE_BREAK.search(data, start, end):
            if adjusted is None:
                adjusted = bytearray(data)
            adjusted[start:end] = _line_break_trivia(data[start:end])
    return data if adjusted is None else bytes(adjusted)


def code_signature(source: str, lang: str) -> Syntax:
    data = source.encode()
    language = LANGUAGES[lang]
    parsed = _parse(data, lang)
    normalized = _normalize_comment_breaks(data, parsed.comments(language))
    if normalized is not data:
        data = normalized
        parsed = _parse(data, lang)
    extras = parsed.extras
    result: list[tuple[str, bytes]] = []
    previous: Node | None = None
    stack: list[tuple[Node, bool]] = [(parsed.root, False)]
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
                and LINE_BREAK.search(data, previous.end_byte, node.start_byte)
            ):
                result.append(("restricted_line_break", b""))
            previous = node
            result.append((node.type, data[node.start_byte : node.end_byte]))
            if node.type == "string":
                result.extend((token.type, token.text) for token in extras.get(node.end_byte, ()))
        else:
            result.append((node.type, b""))
            if node.type in {"import_statement", "export_statement"}:
                result.extend((token.type, token.text) for token in extras.get(node.start_byte, ()))
            stack.append((node, True))
            stack.extend((child, False) for child in reversed(node.children))
    return tuple(result)
