from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set
from itertools import takewhile

from no_comments.diff import Replacement
from no_comments.langs import Comment, Kind

Key = tuple[Kind, str]
Pool = Counter[Key]


def pool(versions: Iterable[Sequence[Comment]]) -> Pool:
    return Counter(c.key for comments in versions for c in comments)


def _in_ranges(comments: Sequence[Comment], ranges: Iterable[range]) -> Iterator[Sequence[Comment]]:
    start = end = 0
    for lines in ranges:
        while start < len(comments) and comments[start].diff_lines.stop <= lines.start:
            start += 1
        end = max(start, end)
        while end < len(comments) and comments[end].diff_lines.start < lines.stop:
            end += 1
        yield comments[start:end]


def _matching_tokens(before: tuple[bytes, ...], after: tuple[bytes, ...]) -> int:
    return sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(before, after, strict=False)))


def _match_prefixes(candidates: Sequence[Comment], matches: Sequence[Comment]) -> Iterator[Comment]:
    remaining = dict.fromkeys(matches)
    by_prefix: dict[tuple[bytes, ...], list[Comment]] = defaultdict(list)
    for match in reversed(matches):
        by_prefix[match.code_prefix].append(match)
    unmatched = []
    for candidate in candidates:
        if exact := by_prefix.get(candidate.code_prefix):
            match = exact.pop()
            del remaining[match]
            yield match
        else:
            unmatched.append(candidate)
    for candidate in sorted(unmatched, key=lambda c: not c.code_prefix):
        match = max(
            remaining, key=lambda c: _matching_tokens(candidate.code_prefix, c.code_prefix)
        )
        del remaining[match]
        yield match


def retained_comments(
    old: Sequence[Comment], new: Sequence[Comment], replaced: Sequence[Replacement]
) -> set[Comment]:
    old_groups = _in_ranges(old, (before for before, _ in replaced))
    new_groups = _in_ranges(new, (after for _, after in replaced))
    used: set[Comment] = set()
    retained: set[Comment] = set()
    for before, after in zip(old_groups, new_groups, strict=True):
        old_by_key: dict[Key, list[Comment]] = defaultdict(list)
        new_by_key: dict[Key, list[Comment]] = defaultdict(list)
        for comment in before:
            if comment not in used:
                old_by_key[comment.key].append(comment)
        for comment in after:
            if comment not in retained:
                new_by_key[comment.key].append(comment)
        for key, candidates in old_by_key.items():
            matches = new_by_key.get(key, [])
            if len(matches) > len(candidates) and any(c.code_prefix for c in candidates):
                retained.update(_match_prefixes(candidates, matches))
                used.update(candidates)
            else:
                for candidate, match in zip(candidates, matches, strict=False):
                    used.add(candidate)
                    retained.add(match)
    return retained


def new_comments(
    current: Mapping[str, tuple[Sequence[Comment], set[int]]],
    previous: Iterable[Pool],
    retained: Set[tuple[str, Comment]] = frozenset(),
) -> list[tuple[str, Comment]]:
    old: Pool = Counter()
    for version in previous:
        old |= version
    surplus = pool(comments for comments, _ in current.values())
    surplus.subtract(old)
    found = []
    for path in sorted(current):
        comments, added = current[path]
        for comment in comments:
            if surplus[comment.key] <= 0 or (path, comment) in retained:
                continue
            if any(line in added for line in comment.diff_lines):
                found.append((path, comment))
                surplus[comment.key] -= 1
    return found
