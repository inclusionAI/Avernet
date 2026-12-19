"""Non-eval recursive-descent DSL parser with finite input/depth/node budgets."""

import json
import re

from ...errors import ContextCollabValidationError as Invalid

_LEXEME_PATTERN = re.compile(
    r'([()\[\]{},:=.]|\$[a-z][a-z0-9_]*|[a-z][a-z0-9_]*|"(?:[^"\\\x00-\x1f]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)'
)


class Parser:
    def __init__(self, source: str):
        if (
            type(source) is not str
            or not source.strip()
            or len(source.encode()) > 32768
        ):
            raise Invalid("DSL source must contain 1..32768 UTF-8 bytes")
        self.tokens, offset = [], 0
        while offset < len(source):
            start_offset = offset
            while offset < len(source) and source[offset].isspace():
                offset += 1
            if offset == len(source):
                break
            # This is a DSL sequence operator, not an HTML comment delimiter.
            if source.startswith("-->", offset):
                self.tokens.append("-->")
                offset += 3
                continue
            match = _LEXEME_PATTERN.match(source, offset)
            if match is None:
                raise Invalid(f"invalid DSL token at offset {start_offset}")
            self.tokens.append(match.group(1))
            offset = match.end()
        self.index, self.nodes = 0, 0

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else ""

    def take(self, expected=None):
        value = self.peek()
        if not value or (expected is not None and value != expected):
            raise Invalid(f"expected {expected or 'value'} at token {self.index}")
        self.index += 1
        return value

    def expression(self, depth=0):
        result = self.value(depth)
        parts = [result]
        while self.peek() == "-->":
            self.take()
            parts.append(self.value(depth))
        return (
            result
            if len(parts) == 1
            else {"method": "sequence", "args": parts, "params": {}}
        )

    def value(self, depth):
        self.nodes += 1
        if depth > 24 or self.nodes > 512:
            raise Invalid("DSL nesting/node budget exceeded")
        token = self.take()
        if token.startswith('"'):
            return json.loads(token)
        if token in {"true", "false", "null"}:
            return json.loads(token)
        if token[0] in "-0123456789":
            value = json.loads(token)
            if isinstance(value, float) and (
                abs(value) == float("inf") or value != value
            ):
                raise Invalid("DSL numbers must be finite")
            return value
        if token.startswith("$"):
            path = token[1:]
            while self.peek() == ".":
                self.take()
                part = self.take()
                if not re.fullmatch(r"[a-z][a-z0-9_]*", part):
                    raise Invalid("invalid DSL reference")
                path += "." + part
            return {"ref": path}
        if token == "[":
            result = []
            while self.peek() != "]":
                result.append(self.expression(depth + 1))
                if self.peek() != ",":
                    break
                self.take()
            self.take("]")
            return result
        if token == "{":
            result = {}
            while self.peek() != "}":
                key = self.take()
                if not key.startswith('"'):
                    raise Invalid("DSL object keys must be quoted")
                key = json.loads(key)
                if key in result:
                    raise Invalid("duplicate DSL object key")
                self.take(":")
                result[key] = self.expression(depth + 1)
                if self.peek() != ",":
                    break
                self.take()
            self.take("}")
            return result
        if not re.fullmatch(r"[a-z][a-z0-9_]*", token):
            raise Invalid("expected DSL method")
        self.take("(")
        args, params = [], {}
        while self.peek() != ")":
            if self.index + 1 < len(self.tokens) and self.tokens[self.index + 1] == "=":
                key = self.take()
                if not re.fullmatch(r"[a-z][a-z0-9_]*", key) or key in params:
                    raise Invalid("duplicate/invalid DSL parameter")
                self.take("=")
                params[key] = self.expression(depth + 1)
            else:
                if params:
                    raise Invalid("positional argument after keyword")
                args.append(self.expression(depth + 1))
            if self.peek() != ",":
                break
            self.take()
        self.take(")")
        return {"method": token, "args": args, "params": params}


def parse(source: str) -> dict:
    parser = Parser(source)
    result = parser.expression()
    if parser.peek() or type(result) is not dict or "method" not in result:
        raise Invalid("DSL must be a complete method expression")
    return result
