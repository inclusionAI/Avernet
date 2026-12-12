"""Conservative, stdlib-only Rust item spans for the BCS E2E coverage gate."""

import re


# Keep literals atomic: punctuation inside one must never open an attribute or
# terminate an item. Block comments nest in Rust; raw strings have a delimiter
# chosen by the author. Handle those two variable-length forms in the scanner.
_TOKEN = re.compile(r'''\s+|//[^\n]*|/\*|(?:br|cr|r)(?P<hashes>\#*)"|"(?:\\.|[^"\\])*"|
                        '(?:\\(?:u\{[\da-fA-F_]+\}|x[\da-fA-F]{2}|.)|[^'\\])'|
                        (?:r\#)?\w+|.''', re.X | re.S)
_COMMENT_DELIMITER = re.compile(r'/\*|\*/')
_CLOSE = {'(': ')', '[': ']', '{': '}'}


def _scan(source):
    """Return tokens, their inclusive line spans, and matching delimiter indices."""
    words, spans, pairs, stack = [], [], {}, []
    pos, line = 0, 1
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        word, end = match[0], match.end()
        if word == '/*':
            depth = 1
            for delim in _COMMENT_DELIMITER.finditer(source, end):
                depth += 1 if delim[0] == '/*' else -1
                if not depth:
                    end = delim.end()
                    break
            else:
                return None
        elif match['hashes'] is not None:
            closer = '"' + match['hashes']
            stop = source.find(closer, end)
            if stop < 0:
                return None
            end = stop + len(closer)
        elif word == '"':  # Unclosed ordinary string.
            return None
        next_line = line + source.count('\n', pos, end)
        if not (word.isspace() or word.startswith('//') or word == '/*'):
            i = len(words)
            if word in _CLOSE:
                stack.append(i)
            elif word in (')', ']', '}'):
                if not stack or _CLOSE[words[stack[-1]]] != word:
                    return None
                pairs[stack.pop()] = i
            words.append(word)
            spans.append((line, next_line))
        pos, line = end, next_line
    return None if stack else (words, spans, pairs)


def _requires_test(words, pairs, start, stop):
    """Prove a predicate false without test or BCS's named test features."""
    expr = words[start:stop]
    if expr == ['test'] or expr in (['feature', '=', '"test-utils"'],
                                    ['feature', '=', '"test-support"']):
        return True
    if (len(expr) < 4 or expr[0] not in ('all', 'any') or expr[1] != '('
            or pairs[start + 1] != stop - 1):
        return False
    args = []
    arg = i = start + 2
    while i < stop - 1:
        if words[i] == ',':
            args.append(_requires_test(words, pairs, arg, i))
            arg = i + 1
        i = pairs.get(i, i) + 1
    if arg < i:
        args.append(_requires_test(words, pairs, arg, i))
    return any(args) if expr[0] == 'all' else bool(args) and all(args)


def _item_end(words, pairs, i):
    if words[i:i + 1] == ['pub']:
        i += 1
        if words[i:i + 1] == ['(']:
            i = pairs[i] + 1
    # `const NAME: ...` is a declaration; `const unsafe fn` ends with its
    # body, not with the next semicolon in the surrounding module.
    if words[i:i + 1] == ['const'] and words[i + 2:i + 3] != [':']:
        i += 1
        if words[i:i + 1] not in (['unsafe'], ['async'], ['fn']):
            return None
    while i < len(words) and words[i] in ('unsafe', 'async'):
        i += 1
    if i >= len(words) or words[i] not in (
            'fn', 'impl', 'mod', 'struct', 'enum', 'trait', 'type', 'const', 'static', 'use'):
        return None
    ends_at_semi = words[i] in ('const', 'static', 'use', 'type')
    i += 1
    while i < len(words):
        word = words[i]
        if word == ';':
            return i
        if word == '{' and not ends_at_semi:
            return pairs[i]
        if word in (')', ']', '}'):
            break
        i = pairs.get(i, i) + 1
    return None


def cfg_test_lines(source):
    """Return only complete source lines belonging to recognized test-only items."""
    scanned = _scan(source)
    if scanned is None:
        return set()
    words, spans, pairs = scanned
    gated = set()
    i = 0
    after_inner_attr = 0
    while i < len(words):
        if words[i:i + 3] == ['#', '!', '[']:
            i = pairs[i + 2] + 1
            after_inner_attr = i
            continue
        # Macro arguments are token trees, not necessarily Rust items.
        if words[i] == '!' and i + 1 in pairs:
            i = pairs[i + 1] + 1
            continue
        if words[i:i + 2] != ['#', '[']:
            i += 1
            continue
        start, test_only = i, False
        while words[i:i + 2] == ['#', '[']:
            close = pairs[i + 1]
            if (words[i + 2:i + 4] == ['cfg', '('] and pairs[i + 3] == close - 1
                    and _requires_test(words, pairs, i + 4, close - 1)):
                test_only = True
            i = close + 1
        # In a generic parameter list `#[cfg(test)] const N: usize` is
        # not an item. Searching for its semicolon would cross the function.
        at_item_boundary = start == after_inner_attr or words[start - 1] in (';', '{', '}')
        end = _item_end(words, pairs, i) if test_only and at_item_boundary else None
        if end is not None:
            # A neighboring production item can share the first or last line.
            first = spans[start][0] + (start > 0 and spans[start - 1][1] == spans[start][0])
            last = spans[end][1] - (end + 1 < len(words) and spans[end + 1][0] == spans[end][1])
            gated.update(range(first, last + 1))
            i = end + 1
    return gated
