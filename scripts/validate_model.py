#!/usr/bin/env python3
"""
Market Sizing Skill — Static Gatekeeper, Zero-Dep YAML Parser & Safe AST DSL Evaluator.

Usage:
    py -3 scripts/validate_model.py --model <path/to/model.yaml> [--json]

Design guarantees:
- Zero third-party dependencies: uses PyYAML if installed, seamlessly falls back to a
  complete pure-stdlib YAML 1.2 subset parser & dumper supporting block scalars,
  nested mappings/sequences, flow collections, comments, and Unicode.
- Strict AST whitelist evaluator shared with calc.py and mirrored 1:1 in dashboard_template.html.
- Enforces PDD v1.0 static rules: 6-dim market_scope, C-tier source ban, three-element binding,
  value+range sanity, DAG cycle & sibling-independence checks, Ruler 2 cross-year static guard,
  and true-red-flag override constraints.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

try:
    import yaml as _pyyaml  # type: ignore
except ImportError:
    _pyyaml = None


# ==============================================================================
# Part 1: Zero-Dependency Pure-Stdlib YAML Parser & Serializer (PyYAML fallback)
# ==============================================================================

_INT_RE = re.compile(r"^[+-]?(?:0|[1-9][0-9]*)$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)$"
)
_BLOCK_SCALAR_RE = re.compile(r"^([|>])([+-]?)(?:\d*)$")


def _strip_inline_comment(line: str) -> str:
    """Strip YAML `#` comment outside single/double quotes (only when preceded by space or at col 0)."""
    in_single = False
    in_double = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                if i + 1 < n and line[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
                return line[:i].rstrip()
        i += 1
    return line.rstrip()


def _find_mapping_colon(text: str) -> int:
    """Find index of key: value separator outside quotes and flow brackets, or -1."""
    in_single = False
    in_double = False
    bracket_depth = 0
    brace_depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            elif ch == "{":
                brace_depth += 1
            elif ch == "}":
                brace_depth = max(0, brace_depth - 1)
            elif ch == ":" and bracket_depth == 0 and brace_depth == 0:
                if i + 1 == n or text[i + 1] in (" ", "\t"):
                    return i
        i += 1
    return -1


def _unescape_double_quoted(s: str) -> str:
    """Decode standard YAML/JSON escape sequences inside double quotes."""
    out: List[str] = []
    i = 0
    n = len(s)
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "\\": "\\",
        '"': '"',
        "/": "/",
        "0": "\0",
        "b": "\b",
        "f": "\f",
    }
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if nxt == "u" and i + 6 <= n:
                hex_part = s[i + 2 : i + 6]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            if nxt == "U" and i + 10 <= n:
                hex_part = s[i + 2 : i + 10]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 10
                    continue
                except ValueError:
                    pass
            out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _parse_scalar(token: str) -> Any:
    """Parse a YAML scalar token into Python primitive."""
    s = token.strip()
    if not s:
        return None
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return _unescape_double_quoted(s[1:-1])
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s):
        return float(s)
    return s


def _split_flow_items(inner: str) -> List[str]:
    """Split top-level comma-separated items inside [...] or {...}."""
    items: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    depth = 0
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if in_double:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(inner[i + 1])
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_single:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and inner[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
                buf.append(ch)
            elif ch == "'":
                in_single = True
                buf.append(ch)
            elif ch in ("[", "{"):
                depth += 1
                buf.append(ch)
            elif ch in ("]", "}"):
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                items.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _parse_flow(text: str) -> Any:
    """Parse a YAML flow value ([...], {...}, or scalar)."""
    s = text.strip()
    if not s:
        return None
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_flow(part) for part in _split_flow_items(inner)]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: Dict[Any, Any] = {}
        for part in _split_flow_items(inner):
            cidx = _find_mapping_colon(part)
            if cidx == -1:
                raise ValueError(f"Invalid flow mapping entry: {part!r}")
            k_raw = part[:cidx].strip()
            v_raw = part[cidx + 1 :].strip()
            key = _parse_scalar(k_raw)
            val = _parse_flow(v_raw)
            out[key] = val
        return out
    return _parse_scalar(s)


def _flow_brackets_balanced(text: str) -> bool:
    """Check whether flow brackets/braces are balanced outside quotes."""
    in_single = False
    in_double = False
    sq = 0
    cu = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "[":
                sq += 1
            elif ch == "]":
                sq -= 1
            elif ch == "{":
                cu += 1
            elif ch == "}":
                cu -= 1
        i += 1
    return sq <= 0 and cu <= 0 and not in_single and not in_double


class _StdlibYamlParser:
    """Indentation-driven pure-stdlib YAML 1.2 subset parser."""

    def __init__(self, text: str) -> None:
        clean = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        self.lines: List[str] = clean.split("\n")
        self.n: int = len(self.lines)
        self.pos: int = 0

    def _skip_ignorable(self) -> None:
        while self.pos < self.n:
            raw = self.lines[self.pos]
            stripped = raw.strip()
            if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
                self.pos += 1
                continue
            break

    def _peek_info(self) -> Optional[Tuple[int, str]]:
        """Return (indent, stripped_without_comment) of next meaningful line, or None."""
        self._skip_ignorable()
        if self.pos >= self.n:
            return None
        raw = self.lines[self.pos]
        indent = len(raw) - len(raw.lstrip(" "))
        content = _strip_inline_comment(raw[indent:])
        return indent, content

    def parse(self) -> Any:
        info = self._peek_info()
        if info is None:
            return None
        indent, _ = info
        return self._parse_node(indent)

    def _collect_multiline_flow(self, initial: str) -> str:
        buf = initial
        while not _flow_brackets_balanced(buf) and self.pos < self.n:
            raw = self.lines[self.pos]
            self.pos += 1
            part = _strip_inline_comment(raw).strip()
            if part:
                buf += " " + part
        return buf

    def _parse_block_scalar(self, style: str, chomp: str, parent_indent: int) -> str:
        collected: List[Tuple[Optional[int], str]] = []
        block_indent: Optional[int] = None

        while self.pos < self.n:
            raw = self.lines[self.pos]
            if raw.strip() == "":
                collected.append((None, ""))
                self.pos += 1
                continue
            cur_indent = len(raw) - len(raw.lstrip(" "))
            if cur_indent <= parent_indent:
                break
            if block_indent is None:
                block_indent = cur_indent
            effective = min(cur_indent, block_indent)
            collected.append((cur_indent, raw[effective:]))
            self.pos += 1

        # Separate trailing empty lines for chomping
        trailing_empties = 0
        while collected and collected[-1][0] is None:
            collected.pop()
            trailing_empties += 1

        if not collected:
            return "" if chomp == "-" else ("\n" * trailing_empties if chomp == "+" else "")

        if style == "|":
            body = "\n".join(text for _, text in collected)
        else:
            # Folded scalar `>`
            parts: List[str] = []
            prev_was_text = False
            empty_run = 0
            for ind, text in collected:
                if ind is None:
                    empty_run += 1
                    continue
                if empty_run > 0:
                    if prev_was_text:
                        parts.append("\n" * empty_run)
                    else:
                        parts.append("\n" * empty_run)
                    empty_run = 0
                elif prev_was_text:
                    parts.append(" ")
                parts.append(text)
                prev_was_text = True
            body = "".join(parts)

        if chomp == "-":
            return body
        if chomp == "+":
            return body + "\n" + ("\n" * trailing_empties)
        return body + "\n"

    def _parse_inline_or_block_value(self, val_str: str, parent_indent: int) -> Any:
        val_str = val_str.strip()
        if val_str:
            m = _BLOCK_SCALAR_RE.match(val_str)
            if m:
                return self._parse_block_scalar(m.group(1), m.group(2), parent_indent)
            if val_str[0] in ("[", "{"):
                full = self._collect_multiline_flow(val_str)
                return _parse_flow(full)
            return _parse_scalar(val_str)

        # Empty inline value -> look ahead for nested block
        nxt = self._peek_info()
        if nxt is None:
            return None
        nxt_indent, nxt_content = nxt
        if nxt_indent > parent_indent:
            return self._parse_node(nxt_indent)
        if nxt_indent == parent_indent and (nxt_content == "-" or nxt_content.startswith("- ")):
            return self._parse_sequence(nxt_indent)
        return None

    def _parse_node(self, indent: int) -> Any:
        info = self._peek_info()
        if info is None:
            return None
        cur_indent, content = info
        if cur_indent < indent:
            return None
        if content == "-" or content.startswith("- "):
            return self._parse_sequence(cur_indent)
        if content.startswith("[") or content.startswith("{"):
            self.pos += 1
            full = self._collect_multiline_flow(content)
            return _parse_flow(full)
        if _find_mapping_colon(content) != -1:
            return self._parse_mapping(cur_indent)
        self.pos += 1
        return _parse_scalar(content)

    def _parse_sequence(self, seq_indent: int) -> List[Any]:
        items: List[Any] = []
        while True:
            info = self._peek_info()
            if info is None:
                break
            cur_indent, content = info
            if cur_indent != seq_indent or not (content == "-" or content.startswith("- ")):
                break

            self.pos += 1
            rest = content[2:].lstrip() if content.startswith("- ") else ""

            if not rest:
                nxt = self._peek_info()
                if nxt is not None and nxt[0] > seq_indent:
                    items.append(self._parse_node(nxt[0]))
                else:
                    items.append(None)
                continue

            # Compact block scalar on sequence item (e.g. `- >-`)
            m = _BLOCK_SCALAR_RE.match(rest)
            if m:
                items.append(self._parse_block_scalar(m.group(1), m.group(2), seq_indent))
                continue

            # Flow collection on sequence item
            if rest[0] in ("[", "{"):
                full = self._collect_multiline_flow(rest)
                items.append(_parse_flow(full))
                continue

            # Nested sequence `- - x`
            if rest == "-" or rest.startswith("- "):
                # Inline nested list item
                sub_indent = seq_indent + (len(content) - len(rest))
                # Handle simple inline nested sequence by pushing back virtual content
                items.append(_parse_scalar(rest[2:].strip()) if rest.startswith("- ") else None)
                continue

            # Compact mapping item `- key: val`
            cidx = _find_mapping_colon(rest)
            if cidx != -1:
                raw_line = self.lines[self.pos - 1]
                dash_idx = raw_line.find("-", seq_indent)
                after_dash = raw_line[dash_idx + 1 :]
                leading_spaces = len(after_dash) - len(after_dash.lstrip(" "))
                item_indent = dash_idx + 1 + max(1, leading_spaces)

                mapping: Dict[Any, Any] = {}
                key = _parse_scalar(rest[:cidx].strip())
                val_str = rest[cidx + 1 :].strip()
                mapping[key] = self._parse_inline_or_block_value(val_str, item_indent)

                # Continue parsing sibling keys of this compact mapping at item_indent
                while True:
                    nxt = self._peek_info()
                    if nxt is None or nxt[0] != item_indent:
                        break
                    nxt_content = nxt[1]
                    if nxt_content == "-" or nxt_content.startswith("- "):
                        break
                    ncidx = _find_mapping_colon(nxt_content)
                    if ncidx == -1:
                        break
                    self.pos += 1
                    nkey = _parse_scalar(nxt_content[:ncidx].strip())
                    nval_str = nxt_content[ncidx + 1 :].strip()
                    mapping[nkey] = self._parse_inline_or_block_value(nval_str, item_indent)

                items.append(mapping)
            else:
                items.append(_parse_scalar(rest))
        return items

    def _parse_mapping(self, map_indent: int) -> Dict[Any, Any]:
        mapping: Dict[Any, Any] = {}
        while True:
            info = self._peek_info()
            if info is None:
                break
            cur_indent, content = info
            if cur_indent != map_indent:
                break
            if content == "-" or content.startswith("- "):
                break
            cidx = _find_mapping_colon(content)
            if cidx == -1:
                raise ValueError(
                    f"YAML parse error near line {self.pos + 1}: expected mapping key:value, got {content!r}"
                )
            self.pos += 1
            key = _parse_scalar(content[:cidx].strip())
            val_str = content[cidx + 1 :].strip()
            mapping[key] = self._parse_inline_or_block_value(val_str, map_indent)
        return mapping


def load_yaml_text(text: str, force_stdlib: bool = False) -> Any:
    """Parse YAML string using PyYAML if available, else pure-stdlib parser."""
    if _pyyaml is not None and not force_stdlib:
        return _pyyaml.safe_load(text)
    return _StdlibYamlParser(text).parse()


def load_yaml_file(path: Union[str, Path], force_stdlib: bool = False) -> Any:
    """Read UTF-8 YAML file and parse into Python objects."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    return load_yaml_text(text, force_stdlib=force_stdlib)


def _format_yaml_scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return "null"
        return repr(val)
    s = str(val)
    # Use JSON-style double quotes for strings with special YAML chars or ambiguity
    needs_quote = (
        s == ""
        or s != s.strip()
        or s in ("null", "Null", "NULL", "~", "true", "True", "TRUE", "false", "False", "FALSE")
        or bool(_INT_RE.match(s))
        or bool(_FLOAT_RE.match(s))
        or any(c in s for c in (":", "#", "[", "]", "{", "}", ",", "&", "*", "!", "|", ">", "'", '"', "%", "@", "`", "\n", "\r", "\t"))
        or s.startswith("-")
        or s.startswith("?")
    )
    if needs_quote:
        return json.dumps(s, ensure_ascii=False)
    return json.dumps(s, ensure_ascii=False)


def _is_simple_scalar_list(obj: Any) -> bool:
    return (
        isinstance(obj, list)
        and len(obj) <= 6
        and all(
            v is None or isinstance(v, (bool, int, float, str)) and len(str(v)) <= 40 and "\n" not in str(v)
            for v in obj
        )
    )


def _dump_yaml_stdlib(obj: Any, indent: int = 0) -> str:
    sp = " " * indent
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return _format_yaml_scalar(obj)
    if isinstance(obj, list):
        if not obj:
            return "[]"
        if _is_simple_scalar_list(obj):
            return "[" + ", ".join(_format_yaml_scalar(v) for v in obj) + "]"
        lines: List[str] = []
        for item in obj:
            if isinstance(item, dict) and item:
                first = True
                for k, v in item.items():
                    k_str = str(k) if isinstance(k, int) else (
                        str(k) if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", str(k)) else json.dumps(str(k), ensure_ascii=False)
                    )
                    prefix = f"{sp}- " if first else f"{sp}  "
                    first = False
                    if isinstance(v, dict) and v:
                        lines.append(f"{prefix}{k_str}:")
                        lines.append(_dump_yaml_stdlib(v, indent + 4))
                    elif isinstance(v, list) and v and not _is_simple_scalar_list(v):
                        lines.append(f"{prefix}{k_str}:")
                        lines.append(_dump_yaml_stdlib(v, indent + 4))
                    else:
                        lines.append(f"{prefix}{k_str}: {_dump_yaml_stdlib(v, indent + 4)}")
            elif isinstance(item, list) and item and not _is_simple_scalar_list(item):
                lines.append(f"{sp}-")
                lines.append(_dump_yaml_stdlib(item, indent + 2))
            else:
                lines.append(f"{sp}- {_dump_yaml_stdlib(item, indent + 2)}")
        return "\n".join(lines)
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        lines = []
        for k, v in obj.items():
            if isinstance(k, int):
                k_str = str(k)
            elif re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", str(k)):
                k_str = str(k)
            else:
                k_str = json.dumps(str(k), ensure_ascii=False)
            if isinstance(v, dict) and v:
                lines.append(f"{sp}{k_str}:")
                lines.append(_dump_yaml_stdlib(v, indent + 2))
            elif isinstance(v, list) and v and not _is_simple_scalar_list(v):
                lines.append(f"{sp}{k_str}:")
                lines.append(_dump_yaml_stdlib(v, indent + 2))
            else:
                lines.append(f"{sp}{k_str}: {_dump_yaml_stdlib(v, indent + 2)}")
        return "\n".join(lines)
    return _format_yaml_scalar(str(obj))


def dump_yaml(obj: Any, force_stdlib: bool = False) -> str:
    """Serialize Python object into clean UTF-8 YAML."""
    if _pyyaml is not None and not force_stdlib:
        return _pyyaml.safe_dump(obj, allow_unicode=True, sort_keys=False, default_flow_style=False)
    return _dump_yaml_stdlib(obj, 0) + "\n"


# ==============================================================================
# Part 2: Safe Declarative Formula DSL Parser & Evaluator (AST Whitelist)
# ==============================================================================

ALLOWED_FUNCTIONS: Dict[str, Tuple[int, Optional[int]]] = {
    # name: (min_args, max_args or None for variadic)
    "pow": (2, 2),
    "cagr_project": (3, 3),
    "sum": (1, None),
    "min": (1, None),
    "max": (1, None),
}


class FormulaError(ValueError):
    """Raised when a formula violates DSL whitelist or fails numerically."""


def parse_dsl_ast(expr: str) -> ast.Expression:
    """Parse and validate formula AST against strict PDD 4.3 whitelist."""
    if not isinstance(expr, str) or not expr.strip():
        raise FormulaError("Formula expression must be a non-empty string.")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise FormulaError(f"Formula syntax error in {expr!r}: {exc.msg}") from exc

    def _check(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            _check(node.body)
            return
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise FormulaError(
                    f"Only numeric constants are allowed in formula, got {node.value!r}."
                )
            if math.isnan(float(node.value)) or math.isinf(float(node.value)):
                raise FormulaError(f"Non-finite constant {node.value!r} is forbidden.")
            return
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                raise FormulaError(f"Invalid identifier context for {node.id!r}.")
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", node.id):
                raise FormulaError(f"Invalid identifier name {node.id!r}.")
            return
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                raise FormulaError(
                    f"Forbidden unary operator {type(node.op).__name__}; only + and - are allowed."
                )
            _check(node.operand)
            return
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                raise FormulaError(
                    "Operator '**' is forbidden for Python/JS parity; use pow(a, b) instead."
                )
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                raise FormulaError(
                    f"Forbidden binary operator {type(node.op).__name__}; only +, -, *, / are allowed."
                )
            _check(node.left)
            _check(node.right)
            return
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise FormulaError("Only direct whitelisted function calls are allowed (no attribute calls).")
            fname = node.func.id
            if fname not in ALLOWED_FUNCTIONS:
                raise FormulaError(
                    f"Forbidden function {fname!r}; allowed functions: {sorted(ALLOWED_FUNCTIONS)}."
                )
            if node.keywords:
                raise FormulaError(f"Keyword arguments are not allowed in {fname}().")
            for arg in node.args:
                if isinstance(arg, ast.Starred):
                    raise FormulaError(f"Starred arguments are not allowed in {fname}().")
            min_a, max_a = ALLOWED_FUNCTIONS[fname]
            argc = len(node.args)
            if argc < min_a or (max_a is not None and argc > max_a):
                expected = f"{min_a}" if max_a == min_a else f">={min_a}"
                raise FormulaError(f"Function {fname}() expects {expected} arguments, got {argc}.")
            for arg in node.args:
                _check(arg)
            return
        raise FormulaError(f"Forbidden AST construct {type(node).__name__} in formula {expr!r}.")

    _check(tree)
    return tree


def extract_dsl_vars(expr: str) -> List[str]:
    """Return ordered unique variable identifiers referenced in a DSL expression."""
    tree = parse_dsl_ast(expr)
    seen: List[str] = []

    def _walk(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            _walk(node.body)
        elif isinstance(node, ast.Name):
            if node.id not in seen:
                seen.append(node.id)
        elif isinstance(node, ast.UnaryOp):
            _walk(node.operand)
        elif isinstance(node, ast.BinOp):
            _walk(node.left)
            _walk(node.right)
        elif isinstance(node, ast.Call):
            for a in node.args:
                _walk(a)

    _walk(tree)
    return seen


def eval_dsl_ast(tree: ast.Expression, env: Dict[str, float]) -> float:
    """Safely evaluate a pre-validated formula AST against a numeric variable dict."""

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise FormulaError(f"Undefined variable {node.id!r} during evaluation.")
            return float(env[node.id])
        if isinstance(node, ast.UnaryOp):
            v = _eval(node.operand)
            return +v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp):
            lv = _eval(node.left)
            rv = _eval(node.right)
            if isinstance(node.op, ast.Add):
                res = lv + rv
            elif isinstance(node.op, ast.Sub):
                res = lv - rv
            elif isinstance(node.op, ast.Mult):
                res = lv * rv
            elif isinstance(node.op, ast.Div):
                if abs(rv) < 1e-15:
                    raise FormulaError("Division by zero in formula evaluation.")
                res = lv / rv
            else:
                raise FormulaError(f"Unsupported binary op {type(node.op).__name__}.")
            if not math.isfinite(res):
                raise FormulaError("Formula produced non-finite value.")
            return res
        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            fname = node.func.id
            vals = [_eval(a) for a in node.args]
            if fname == "pow":
                base, exp = vals
                if base < 0 and not float(exp).is_integer():
                    raise FormulaError(f"pow({base}, {exp}) produces complex number.")
                try:
                    res = math.pow(base, exp)
                except (ValueError, OverflowError) as exc:
                    raise FormulaError(f"pow({base}, {exp}) failed: {exc}") from exc
            elif fname == "cagr_project":
                base, rate, years = vals
                if 1.0 + rate < 0 and not float(years).is_integer():
                    raise FormulaError(f"cagr_project({base}, {rate}, {years}) invalid base.")
                try:
                    res = base * math.pow(1.0 + rate, years)
                except (ValueError, OverflowError) as exc:
                    raise FormulaError(f"cagr_project failed: {exc}") from exc
            elif fname == "sum":
                res = float(sum(vals))
            elif fname == "min":
                res = float(min(vals))
            elif fname == "max":
                res = float(max(vals))
            else:
                raise FormulaError(f"Unknown function {fname!r}.")
            if not math.isfinite(res):
                raise FormulaError(f"Function {fname}() produced non-finite value.")
            return res
        raise FormulaError(f"Unsupported AST node {type(node).__name__}.")

    return _eval(tree)


def eval_dsl_expr(expr: str, env: Dict[str, float]) -> float:
    return eval_dsl_ast(parse_dsl_ast(expr), env)


def _extract_mul_div_var_groups(expr: str) -> List[Tuple[Set[str], Set[str]]]:
    """
    Collect pairs of variable sets combined directly by `*` or `/`,
    excluding variables inside the 1st argument (historical base) of `cagr_project(base, rate, years)`.
    """
    tree = parse_dsl_ast(expr)
    pairs: List[Tuple[Set[str], Set[str]]] = []

    def _vars_in(node: ast.AST, in_cagr_base: bool = False) -> Set[str]:
        if isinstance(node, ast.Name):
            return set() if in_cagr_base else {node.id}
        if isinstance(node, ast.UnaryOp):
            return _vars_in(node.operand, in_cagr_base)
        if isinstance(node, ast.BinOp):
            return _vars_in(node.left, in_cagr_base) | _vars_in(node.right, in_cagr_base)
        if isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            out: Set[str] = set()
            for idx, arg in enumerate(node.args):
                is_base = node.func.id == "cagr_project" and idx == 0
                out |= _vars_in(arg, in_cagr_base or is_base)
            return out
        return set()

    def _walk(node: ast.AST) -> None:
        if isinstance(node, ast.Expression):
            _walk(node.body)
        elif isinstance(node, ast.UnaryOp):
            _walk(node.operand)
        elif isinstance(node, ast.BinOp):
            if isinstance(node.op, (ast.Mult, ast.Div)):
                lv = _vars_in(node.left)
                rv = _vars_in(node.right)
                if lv and rv:
                    pairs.append((lv, rv))
            _walk(node.left)
            _walk(node.right)
        elif isinstance(node, ast.Call):
            assert isinstance(node.func, ast.Name)
            for idx, arg in enumerate(node.args):
                if node.func.id == "cagr_project" and idx == 0:
                    continue
                _walk(arg)

    _walk(tree)
    return pairs


# ==============================================================================
# Part 3: Comprehensive Static Model Validator (PDD v1.0 Gatekeeper)
# ==============================================================================

VALID_GEO_LEVELS = {"national", "provincial"}
VALID_HORIZON_TYPES = {"historical", "current", "forecast"}
VALID_MEASUREMENT_TYPES = {"value", "volume", "both"}
VALID_CHAIN_NODE_TYPES = {"end_user_gross", "provider_net", "custom_node"}
VALID_TIERS = {"ACTUAL", "ACTUAL_SEGMENT", "TAM", "SAM", "SOM"}
TIER_ORDER = {"ACTUAL": 0, "ACTUAL_SEGMENT": 1, "TAM": 0, "SAM": 1, "SOM": 2}
VALID_SOURCE_TIERS = {"A", "B", "BYOD"}
VALID_DERIVATION_TYPES = {"direct", "proxy", "analogy", "placeholder"}
VALID_FORMULA_MODES = {"direct", "proxy", "analogy"}
VALID_METHOD_TYPES = {
    "demand_top_down",
    "demand_bottom_up",
    "supply_top_down",
    "supply_bottom_up",
    "value_theory",
}
VALID_ADOPTION_MODES = {"single_anchor", "interval", "dual_caliber"}


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _is_nonempty_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip()) and "[待补充]" not in v


def normalize_year_tier_plan(raw_plan: Any) -> Dict[int, List[str]]:
    """Normalize year_tier_plan keys to int regardless of YAML string/int parsing."""
    out: Dict[int, List[str]] = {}
    if not isinstance(raw_plan, dict):
        return out
    for k, v in raw_plan.items():
        try:
            yr = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, list):
            out[yr] = [str(x).upper() for x in v]
    return out


def infer_path_measurement(path_obj: Dict[str, Any], scope_measurement: str) -> str:
    m = str(path_obj.get("measurement") or "").strip().lower()
    if m in ("value", "volume"):
        return m
    return "volume" if scope_measurement == "volume" else "value"


def infer_path_role(path_id: str, path_obj: Dict[str, Any], index_in_group: int) -> str:
    role = str(path_obj.get("role") or "").strip().lower()
    if role in ("path_a", "path_b"):
        return role
    low = path_id.lower()
    if low.startswith("path_a") or "_path_a" in low:
        return "path_a"
    if low.startswith("path_b") or "_path_b" in low:
        return "path_b"
    return "path_a" if index_in_group == 0 else "path_b"


def get_path_output_node_id(path_obj: Dict[str, Any]) -> Optional[str]:
    nodes = path_obj.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return None
    for n in nodes:
        if isinstance(n, dict) and n.get("is_output") is True and n.get("id"):
            return str(n["id"])
    last = nodes[-1]
    if isinstance(last, dict) and last.get("id"):
        return str(last["id"])
    return None


def validate_model(model: Any) -> Dict[str, Any]:
    """Run all PDD v1.0 static checks against a parsed model dict."""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    def add_err(code: str, field: str, message: str) -> None:
        errors.append({"code": code, "field": field, "message": message})

    def add_warn(code: str, field: str, message: str) -> None:
        warnings.append({"code": code, "field": field, "message": message})

    if not isinstance(model, dict):
        add_err("ROOT_NOT_DICT", "$", "model.yaml 顶层必须是键值对映射（dict）。")
        return {"valid": False, "errors": errors, "warnings": warnings, "summary": {}}

    # 1. Top-level metadata (changelog optional for minimal models; warned below if empty)
    for req in ("schema_version", "project_id", "version", "status", "market_scope", "evidences", "assumptions", "paths", "triangulation"):
        if req not in model or model[req] is None:
            add_err("MISSING_TOP_FIELD", req, f"缺少顶层必填字段 `{req}`。")

    status = str(model.get("status") or "")
    if status not in ("draft", "confirmed"):
        add_err("INVALID_STATUS", "status", f"`status` 必须为 draft 或 confirmed，当前为 {status!r}。")

    version = model.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        add_err("INVALID_VERSION", "version", f"`version` 必须为正整数，当前为 {version!r}。")

    # 2. 6-dim market_scope check
    scope = model.get("market_scope")
    horizon_years: Dict[int, str] = {}
    scope_measurement = "value"
    if not isinstance(scope, dict):
        add_err("INVALID_SCOPE", "market_scope", "`market_scope` 必须为映射对象。")
    else:
        if not _is_nonempty_str(scope.get("product_boundary")):
            add_err("SCOPE_PRODUCT_MISSING", "market_scope.product_boundary", "维度 1（品类边界）为空或仍含 `[待补充]`，禁止放行。")
        if not _is_nonempty_str(scope.get("taxonomy_basis")):
            add_warn("SCOPE_TAXONOMY_EMPTY", "market_scope.taxonomy_basis", "建议填写品类分类依据出处（国标/协会/招股书）。")

        geo = scope.get("geography")
        if not isinstance(geo, dict):
            add_err("SCOPE_GEO_MISSING", "market_scope.geography", "维度 2（地域边界）必须包含 scope 与 level。")
        else:
            if not _is_nonempty_str(geo.get("scope")):
                add_err("SCOPE_GEO_EMPTY", "market_scope.geography.scope", "地域边界 `scope` 不可为空或含 `[待补充]`。")
            glevel = str(geo.get("level") or "").strip().lower()
            if glevel not in VALID_GEO_LEVELS:
                add_err(
                    "SCOPE_GEO_OUT_OF_MVP",
                    "market_scope.geography.level",
                    f"地域层级 `{glevel}` 超出 MVP 范围（仅支持 national 中国大陆全国 / provincial 31 省级行政区，不支持海外/全球或地级市）。",
                )

        th = scope.get("time_horizon")
        if not isinstance(th, list) or not th:
            add_err("SCOPE_TIME_MISSING", "market_scope.time_horizon", "维度 3（时间年份）必须为非空列表。")
        else:
            for idx, item in enumerate(th):
                if not isinstance(item, dict):
                    add_err("SCOPE_TIME_ITEM", f"market_scope.time_horizon[{idx}]", "时间年份项须为 {year, type} 对象。")
                    continue
                yr = item.get("year")
                htype = str(item.get("type") or "")
                if not isinstance(yr, int) or isinstance(yr, bool) or yr < 1990 or yr > 2100:
                    add_err("SCOPE_TIME_YEAR", f"market_scope.time_horizon[{idx}].year", f"非法年份 {yr!r}。")
                if htype not in VALID_HORIZON_TYPES:
                    add_err("SCOPE_TIME_TYPE", f"market_scope.time_horizon[{idx}].type", f"年份类型必须为 {sorted(VALID_HORIZON_TYPES)} 之一。")
                if isinstance(yr, int) and not isinstance(yr, bool):
                    horizon_years[yr] = htype

        mtype = str(scope.get("measurement_type") or "").strip().lower()
        if mtype not in VALID_MEASUREMENT_TYPES:
            add_err("SCOPE_MEASUREMENT_INVALID", "market_scope.measurement_type", f"维度 4（量/额口径）必须为 {sorted(VALID_MEASUREMENT_TYPES)} 之一。")
        else:
            scope_measurement = mtype

        cnode = scope.get("chain_node")
        if not isinstance(cnode, dict):
            add_err("SCOPE_CHAIN_NODE_MISSING", "market_scope.chain_node", "维度 5（计算节点）必须包含 type 与 domain_label。")
        else:
            ctype = str(cnode.get("type") or "")
            if ctype not in VALID_CHAIN_NODE_TYPES:
                add_err("SCOPE_CHAIN_NODE_TYPE", "market_scope.chain_node.type", f"计算节点底层枚举必须为 {sorted(VALID_CHAIN_NODE_TYPES)} 之一。")
            if not _is_nonempty_str(cnode.get("domain_label")):
                add_err("SCOPE_CHAIN_NODE_LABEL", "market_scope.chain_node.domain_label", "计算节点行业行话说明 `domain_label` 不可为空。")

        ytp = normalize_year_tier_plan(scope.get("year_tier_plan"))
        if not ytp:
            add_err("SCOPE_TIER_PLAN_MISSING", "market_scope.year_tier_plan", "维度 6（目标层级 year_tier_plan）不可为空。")
        else:
            all_planned_tiers: Set[str] = set()
            for yr, tiers in ytp.items():
                if not tiers:
                    add_err("SCOPE_TIER_EMPTY", f"market_scope.year_tier_plan.{yr}", f"{yr} 年目标层级列表为空。")
                for t in tiers:
                    if t not in VALID_TIERS:
                        add_err("SCOPE_TIER_INVALID", f"market_scope.year_tier_plan.{yr}", f"非法目标层级 {t!r}，仅允许 ACTUAL/ACTUAL_SEGMENT/TAM/SAM/SOM。")
                    all_planned_tiers.add(t)
                if yr in horizon_years and horizon_years[yr] == "historical" and "SOM" in tiers:
                    add_warn("SCOPE_HISTORICAL_SOM", f"market_scope.year_tier_plan.{yr}", f"{yr} 为历史年却包含 SOM，请确认是否确需历史份额模拟。")
            for hyr in horizon_years:
                if hyr not in ytp:
                    add_err("SCOPE_TIER_YEAR_MISSING", f"market_scope.year_tier_plan.{hyr}", f"时间年份 {hyr} 未在 year_tier_plan 中声明目标层级。")
            if "SAM" in all_planned_tiers and not _is_nonempty_str(scope.get("sam_constraints")):
                add_warn("SCOPE_SAM_CONSTRAINTS", "market_scope.sam_constraints", "目标层级包含 SAM，建议明确填写 `sam_constraints` 细分约束条件。")
            if "SOM" in all_planned_tiers and not _is_nonempty_str(scope.get("som_constraints")):
                add_warn("SCOPE_SOM_CONSTRAINTS", "market_scope.som_constraints", "目标层级包含 SOM，建议明确填写 `som_constraints` 短期约束条件。")

    # 3. Evidences audit (C-tier ban + required fields)
    evidences = model.get("evidences")
    ev_map: Dict[str, Dict[str, Any]] = {}
    if not isinstance(evidences, dict):
        add_err("INVALID_EVIDENCES", "evidences", "`evidences` 必须为字典映射（即使为空也须为 `{}`）。")
    else:
        for ev_id, ev in evidences.items():
            eid = str(ev_id)
            if not isinstance(ev, dict):
                add_err("EVIDENCE_NOT_DICT", f"evidences.{eid}", "单条证据必须为对象。")
                continue
            ev_map[eid] = ev
            tier = str(ev.get("source_tier") or "").strip().upper()
            if tier == "C":
                add_err("FORBIDDEN_C_TIER_SOURCE", f"evidences.{eid}.source_tier", "严禁将 C 级受限源（付费/登录/反爬墙）直接入账；请改用同轨 A/B 公开源或由用户放入 inputs/ 标 BYOD。")
            elif tier not in VALID_SOURCE_TIERS:
                add_err("INVALID_SOURCE_TIER", f"evidences.{eid}.source_tier", f"无效数据源级别 {tier!r}（仅允许 A / B / BYOD，严禁使用旧 T1~T4）。")
            if not _is_nonempty_str(ev.get("metric")):
                add_err("EVIDENCE_METRIC_MISSING", f"evidences.{eid}.metric", "缺少证据指标说明 `metric`。")
            if not _is_number(ev.get("value")):
                add_err("EVIDENCE_VALUE_INVALID", f"evidences.{eid}.value", "证据原始值 `value` 必须为有限数字。")
            if not _is_nonempty_str(ev.get("unit")):
                add_err("EVIDENCE_UNIT_MISSING", f"evidences.{eid}.unit", "缺少证据单位 `unit`。")
            syr = ev.get("stat_year")
            if not isinstance(syr, int) or isinstance(syr, bool) or syr < 1980 or syr > 2100:
                add_err("EVIDENCE_YEAR_INVALID", f"evidences.{eid}.stat_year", f"证据统计年份 `stat_year` 必须为有效整数年份，当前为 {syr!r}。")
            for req_f in ("chain_stage", "geo_scope", "source_name", "source_ref"):
                if not _is_nonempty_str(ev.get(req_f)):
                    add_err("EVIDENCE_FIELD_MISSING", f"evidences.{eid}.{req_f}", f"证据缺少必填审计字段 `{req_f}`。")

    # 4. Assumptions audit (Three-element binding & value+range)
    assumptions = model.get("assumptions")
    asmp_map: Dict[str, Dict[str, Any]] = {}
    if not isinstance(assumptions, dict) or not assumptions:
        add_err("INVALID_ASSUMPTIONS", "assumptions", "`assumptions` 必须为非空字典。")
    else:
        for a_id, a in assumptions.items():
            aid = str(a_id)
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", aid):
                add_err("ASSUMPTION_ID_INVALID", f"assumptions.{aid}", "参数 ID 必须为合法标识符（字母/下划线开头，仅含字母数字下划线）。")
            if not isinstance(a, dict):
                add_err("ASSUMPTION_NOT_DICT", f"assumptions.{aid}", "单条参数必须为对象。")
                continue
            asmp_map[aid] = a
            if not _is_nonempty_str(a.get("label")):
                add_err("ASSUMPTION_LABEL_MISSING", f"assumptions.{aid}.label", "缺少参数中文名 `label`。")
            if not _is_nonempty_str(a.get("unit")):
                add_err("ASSUMPTION_UNIT_MISSING", f"assumptions.{aid}.unit", "缺少参数单位 `unit`（无量纲比例请填 `比例` 或 `倍数`）。")
            if not _is_number(a.get("value")):
                add_err("ASSUMPTION_VALUE_INVALID", f"assumptions.{aid}.value", "参数采用值 `value` 必须为有限数字。")

            # Reject deprecated three-scenario keys
            for old_key in ("conservative", "base", "optimistic", "low", "mid", "high"):
                if old_key in a and "value" not in a:
                    add_err("DEPRECATED_THREE_SCENARIO", f"assumptions.{aid}.{old_key}", "已废除三情景结构，请统一使用 `value`（采用值）+ `range: [min, max]`（合理范围）。")

            rng = a.get("range")
            if rng is not None:
                if not isinstance(rng, list) or len(rng) != 2 or not all(_is_number(x) for x in rng):
                    add_err("ASSUMPTION_RANGE_INVALID", f"assumptions.{aid}.range", "`range` 必须为 null 或包含 2 个数字的 `[min, max]`。")
                else:
                    rmin, rmax = float(rng[0]), float(rng[1])
                    if rmin > rmax:
                        add_err("ASSUMPTION_RANGE_ORDER", f"assumptions.{aid}.range", f"`range` 下限 ({rmin}) 不可大于上限 ({rmax})。")
                    elif _is_number(a.get("value")):
                        v = float(a["value"])
                        if v < rmin - 1e-12 or v > rmax + 1e-12:
                            add_err("ASSUMPTION_VALUE_OUT_OF_RANGE", f"assumptions.{aid}", f"采用值 `value` ({v}) 超出合理范围 `range` [{rmin}, {rmax}]。")

            sb = a.get("slider_bounds")
            if sb is not None:
                if not isinstance(sb, list) or len(sb) != 3 or not all(_is_number(x) for x in sb):
                    add_err("ASSUMPTION_SLIDER_INVALID", f"assumptions.{aid}.slider_bounds", "`slider_bounds` 必须为 `[min, max, step]` 三元数字列表。")
                elif float(sb[0]) >= float(sb[1]) or float(sb[2]) <= 0:
                    add_err("ASSUMPTION_SLIDER_ORDER", f"assumptions.{aid}.slider_bounds", "`slider_bounds` 须满足 min < max 且 step > 0。")

            if not _is_nonempty_str(a.get("rationale")):
                add_err("ASSUMPTION_RATIONALE_MISSING", f"assumptions.{aid}.rationale", "三要素强绑定：缺少假设依据 `rationale`。")

            dtype = str(a.get("derivation_type") or "").strip().lower()
            if dtype not in VALID_DERIVATION_TYPES:
                add_err("ASSUMPTION_DERIVATION_INVALID", f"assumptions.{aid}.derivation_type", f"`derivation_type` 必须为 {sorted(VALID_DERIVATION_TYPES)} 之一，当前为 {dtype!r}。")

            raw_needs_res = a.get("needs_research")
            if raw_needs_res is None:
                needs_res = dtype == "placeholder"
            elif isinstance(raw_needs_res, bool):
                needs_res = raw_needs_res
            else:
                add_err("ASSUMPTION_NEEDS_RESEARCH_TYPE", f"assumptions.{aid}.needs_research", "`needs_research` 必须为布尔值 true/false。")
                needs_res = dtype == "placeholder"

            eids = a.get("evidence_ids")
            if eids is None:
                eids = []
            if not isinstance(eids, list):
                add_err("ASSUMPTION_EVIDENCE_IDS_TYPE", f"assumptions.{aid}.evidence_ids", "`evidence_ids` 必须为字符串列表。")
                eids = []
            else:
                for eid in eids:
                    if str(eid) not in ev_map:
                        add_err("ASSUMPTION_EVIDENCE_NOT_FOUND", f"assumptions.{aid}.evidence_ids", f"引用的证据 ID `{eid}` 未在 `evidences` 中定义。")

            if dtype == "direct" and not eids:
                add_err("DIRECT_MISSING_EVIDENCE", f"assumptions.{aid}.evidence_ids", "`derivation_type: direct`（直接取数）必须绑定至少 1 条有效 `evidence_ids`。")
            if dtype == "placeholder":
                if raw_needs_res is False:
                    add_err("PLACEHOLDER_NEEDS_RESEARCH_FLAG", f"assumptions.{aid}.needs_research", "`derivation_type: placeholder`（经验假设）不可显式设 `needs_research: false`。")
                if rng is None:
                    add_warn("PLACEHOLDER_RANGE_RECOMMENDED", f"assumptions.{aid}.range", "经验假设建议提供物理参考范围 `range: [min, max]` 以便敏感性与收敛诊断（缺省时滑块将自动推导）。")
            elif needs_res is True:
                add_warn("NON_PLACEHOLDER_NEEDS_RESEARCH", f"assumptions.{aid}.needs_research", "非 placeholder 参数标了 `needs_research: true`。")

    # 5. Paths, DSL Whitelist, DAG Cycles, Independence & Cross-Year Guard
    paths = model.get("paths")
    all_nodes: Dict[str, Dict[str, Any]] = {}
    node_owner_path: Dict[str, str] = {}
    node_deps: Dict[str, List[str]] = {}
    path_meta: Dict[str, Dict[str, Any]] = {}
    scope_groups: Dict[Tuple[int, str, str], List[str]] = {}

    if not isinstance(paths, dict) or not paths:
        add_err("INVALID_PATHS", "paths", "`paths` 必须为非空路径字典。")
    else:
        for pid, pobj in paths.items():
            path_id = str(pid)
            if not isinstance(pobj, dict):
                add_err("PATH_NOT_DICT", f"paths.{path_id}", "路径定义必须为对象。")
                continue
            if not _is_nonempty_str(pobj.get("name")):
                add_err("PATH_NAME_MISSING", f"paths.{path_id}.name", "路径缺少名称 `name`。")
            for banned in ("蓝军", "红军", "红蓝对抗"):
                if banned in str(pobj.get("name") or ""):
                    add_err("BANNED_MILITARY_TERM", f"paths.{path_id}.name", f"禁用军旅黑话 `{banned}`，请使用「路径 A/B：视角 · 方法名」。")

            mtype = str(pobj.get("method_type") or "").strip().lower()
            if mtype in ("analogy", "benchmark", "benchmarking"):
                add_err("ANALOGY_AS_METHOD_TYPE", f"paths.{path_id}.method_type", "严禁将类比/对标列为独立路径 `method_type`（PDD 4.2.1 仅允许 2×2 供需上下四法或 value_theory）；类比仅用于因子定标层。")
            elif mtype not in VALID_METHOD_TYPES:
                add_err("PATH_METHOD_INVALID", f"paths.{path_id}.method_type", f"`method_type` 必须为 {sorted(VALID_METHOD_TYPES)} 之一，当前为 {mtype!r}。")

            tyr = pobj.get("target_year")
            if not isinstance(tyr, int) or isinstance(tyr, bool):
                add_err("PATH_YEAR_INVALID", f"paths.{path_id}.target_year", f"路径 `target_year` 必须为整数年份，当前为 {tyr!r}。")
            elif horizon_years and tyr not in horizon_years:
                add_err("PATH_YEAR_NOT_IN_SCOPE", f"paths.{path_id}.target_year", f"路径年份 {tyr} 未在 `market_scope.time_horizon` 中声明。")

            is_hist_path = isinstance(tyr, int) and horizon_years.get(tyr) == "historical"
            sel_rat = pobj.get("selection_rationale")
            why_not = pobj.get("why_not_alternative")
            if not _is_nonempty_str(sel_rat):
                if is_hist_path:
                    add_warn("PATH_RATIONALE_MISSING", f"paths.{path_id}.selection_rationale", "建议简明填写历史实绩基线的出处说明 `selection_rationale`。")
                else:
                    add_err("PATH_RATIONALE_MISSING", f"paths.{path_id}.selection_rationale", "预测路径缺少选型依据 `selection_rationale`。")
            elif len(str(sel_rat)) > 110:
                add_warn("PATH_RATIONALE_LONG", f"paths.{path_id}.selection_rationale", f"选型依据偏长（{len(str(sel_rat))} 字），建议控制在 ≤80 字以内。")
            if not is_hist_path:
                if not _is_nonempty_str(why_not):
                    add_warn("PATH_WHY_NOT_MISSING", f"paths.{path_id}.why_not_alternative", "建议填写预测路径的 `why_not_alternative`（为何暂未用 1 个常见替代法）。")
                elif len(str(why_not)) > 110:
                    add_warn("PATH_WHY_NOT_LONG", f"paths.{path_id}.why_not_alternative", f"备选排除说明偏长（{len(str(why_not))} 字），建议控制在 ≤80 字以内。")

            ttier = str(pobj.get("target_tier") or "").strip().upper()
            if ttier not in VALID_TIERS:
                add_err("PATH_TIER_INVALID", f"paths.{path_id}.target_tier", f"路径 `target_tier` 必须为 ACTUAL/ACTUAL_SEGMENT/TAM/SAM/SOM，当前为 {ttier!r}。")

            pmeas = infer_path_measurement(pobj, scope_measurement)
            path_meta[path_id] = {
                "target_year": tyr,
                "target_tier": ttier,
                "measurement": pmeas,
                "method_type": mtype,
            }
            if isinstance(tyr, int) and ttier in VALID_TIERS:
                scope_groups.setdefault((tyr, ttier, pmeas), []).append(path_id)

            nodes = pobj.get("nodes")
            if not isinstance(nodes, list) or not nodes:
                add_err("PATH_NODES_EMPTY", f"paths.{path_id}.nodes", "路径必须包含至少 1 个公式节点 `nodes`。")
                continue

            for idx, node in enumerate(nodes):
                if not isinstance(node, dict):
                    add_err("NODE_NOT_DICT", f"paths.{path_id}.nodes[{idx}]", "公式节点必须为对象。")
                    continue
                nid = str(node.get("id") or "").strip()
                if not nid or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", nid):
                    add_err("NODE_ID_INVALID", f"paths.{path_id}.nodes[{idx}].id", f"节点 ID {nid!r} 不合法。")
                    continue
                if nid in all_nodes:
                    add_err("NODE_ID_DUPLICATE", f"paths.{path_id}.nodes[{idx}].id", f"节点 ID `{nid}` 重复定义。")
                    continue
                if nid in asmp_map:
                    add_err("NODE_ASMP_COLLISION", f"paths.{path_id}.nodes[{idx}].id", f"节点 ID `{nid}` 与 `assumptions` 变量名冲突。")
                    continue
                if not _is_nonempty_str(node.get("label")):
                    add_err("NODE_LABEL_MISSING", f"paths.{path_id}.nodes[{idx}].label", f"节点 `{nid}` 缺少 `label`。")
                if not _is_nonempty_str(node.get("unit")):
                    add_err("NODE_UNIT_MISSING", f"paths.{path_id}.nodes[{idx}].unit", f"节点 `{nid}` 缺少 `unit`。")
                fmode = str(node.get("formula_mode") or "direct").strip().lower()
                if fmode not in VALID_FORMULA_MODES:
                    add_err("NODE_FORMULA_MODE_INVALID", f"paths.{path_id}.nodes[{idx}].formula_mode", f"节点 `{nid}` 的 `formula_mode` 必须为 {sorted(VALID_FORMULA_MODES)}。")

                expr = node.get("expr")
                try:
                    refs = extract_dsl_vars(str(expr) if expr is not None else "")
                except FormulaError as exc:
                    add_err("DSL_INVALID", f"paths.{path_id}.nodes[{idx}].expr", f"节点 `{nid}` 公式不合法：{exc}")
                    refs = []
                all_nodes[nid] = node
                node_owner_path[nid] = path_id
                node_deps[nid] = refs

        # Variable resolution & cross-path independence
        for nid, refs in node_deps.items():
            owner_pid = node_owner_path[nid]
            owner_meta = path_meta[owner_pid]
            for var in refs:
                if var in asmp_map:
                    continue
                if var in all_nodes:
                    ref_pid = node_owner_path[var]
                    if ref_pid != owner_pid:
                        ref_meta = path_meta[ref_pid]
                        same_group = (
                            ref_meta["target_year"] == owner_meta["target_year"]
                            and ref_meta["target_tier"] == owner_meta["target_tier"]
                            and ref_meta["measurement"] == owner_meta["measurement"]
                        )
                        if same_group:
                            add_err(
                                "SIBLING_PATH_CROSS_REF",
                                f"paths.{owner_pid}.nodes.{nid}",
                                f"禁止交叉验证路径互相引用：节点 `{nid}` 引用了同口径竞争路径 `{ref_pid}` 的节点 `{var}`（违反双路径独立性）。",
                            )
                        else:
                            # Allow TAM -> SAM -> SOM funnel attachment within same year, or cross-year base projection
                            o_t = TIER_ORDER.get(owner_meta["target_tier"], 9)
                            r_t = TIER_ORDER.get(ref_meta["target_tier"], 9)
                            if ref_meta["target_year"] == owner_meta["target_year"] and r_t >= o_t:
                                add_warn(
                                    "UNUSUAL_CROSS_PATH_REF",
                                    f"paths.{owner_pid}.nodes.{nid}",
                                    f"节点 `{nid}` 引用了路径 `{ref_pid}` 的节点 `{var}`，请确认不存在层级倒挂或循环逻辑。",
                                )
                    continue
                add_err("UNDEFINED_VARIABLE", f"paths.{owner_pid}.nodes.{nid}", f"公式引用的变量 `{var}` 既未在 `assumptions` 定义，也不是已定义的公式节点。")

        # DAG cycle detection (3-color DFS)
        color: Dict[str, int] = {nid: 0 for nid in all_nodes}

        def _dfs(u: str, trail: List[str]) -> None:
            color[u] = 1
            for v in node_deps.get(u, []):
                if v not in all_nodes:
                    continue
                if color[v] == 1:
                    cyc = " -> ".join(trail[trail.index(v) :] + [v]) if v in trail else f"{u} -> {v}"
                    add_err("CYCLIC_DEPENDENCY", f"nodes.{u}", f"检测到公式循环依赖：{cyc}。")
                elif color[v] == 0:
                    _dfs(v, trail + [v])
            color[u] = 2

        for nid in all_nodes:
            if color[nid] == 0:
                _dfs(nid, [nid])

        # Dual-path pairing & anti-pseudo-triangulation check
        def _collect_leaf_assumptions(nid: str, visited: Optional[Set[str]] = None) -> Set[str]:
            if visited is None:
                visited = set()
            if nid in visited:
                return set()
            visited.add(nid)
            leaves: Set[str] = set()
            for v in node_deps.get(nid, []):
                if v in asmp_map:
                    leaves.add(v)
                elif v in all_nodes:
                    leaves |= _collect_leaf_assumptions(v, visited)
            return leaves

        for (yr, tier, meas), pids in scope_groups.items():
            if len(pids) < 2:
                if horizon_years.get(yr) != "historical":
                    add_warn(
                        "SINGLE_PATH_ONLY",
                        f"paths({yr}:{tier}:{meas})",
                        f"{yr}年 {tier}({meas}) 仅有 1 条路径 `{pids[0]}`，缺少第二条正交交叉验证路径。",
                    )
            elif len(pids) == 2:
                p1, p2 = pids
                m1 = path_meta[p1]["method_type"]
                m2 = path_meta[p2]["method_type"]
                out1 = get_path_output_node_id(paths[p1])
                out2 = get_path_output_node_id(paths[p2])
                if out1 and out2:
                    l1 = _collect_leaf_assumptions(out1)
                    l2 = _collect_leaf_assumptions(out2)
                    shared = l1 & l2
                    min_len = min(len(l1), len(l2))
                    if m1 == m2 and min_len > 0 and (len(shared) / min_len) >= 0.5:
                        add_warn(
                            "PSEUDO_TRIANGULATION_RISK",
                            f"paths({yr}:{tier}:{meas})",
                            f"路径 `{p1}` 与 `{p2}` 同属 `{m1}` 且共用核心假设 {sorted(shared)}，请核查是否存在伪交叉验证风险。",
                        )

        # 6. Ruler 2 Static Cross-Year Guard (for `*` and `/` outside cagr_project base)
        def _get_direct_years(var: str, visited: Optional[Set[str]] = None) -> Tuple[Set[int], bool]:
            """Return (set_of_direct_evidence_years, has_exempt) for an assumption or node."""
            if visited is None:
                visited = set()
            if var in visited:
                return set(), False
            visited.add(var)
            if var in asmp_map:
                a = asmp_map[var]
                if _is_nonempty_str(a.get("cross_year_exempt_reason")):
                    return set(), True
                dtype = str(a.get("derivation_type") or "").lower()
                if dtype not in ("direct",):
                    return set(), False
                yrs: Set[int] = set()
                for eid in (a.get("evidence_ids") or []):
                    ev = ev_map.get(str(eid))
                    if ev and isinstance(ev.get("stat_year"), int):
                        yrs.add(int(ev["stat_year"]))
                return yrs, False
            if var in all_nodes:
                expr_s = str(all_nodes[var].get("expr") or "")
                # If node uses cagr_project, it is an explicit year-projection node; trust its owner target_year
                if "cagr_project" in expr_s:
                    tyr_n = path_meta[node_owner_path[var]]["target_year"]
                    return ({int(tyr_n)} if isinstance(tyr_n, int) else set()), False
                yrs = set()
                for dep in node_deps.get(var, []):
                    dy, _ = _get_direct_years(dep, visited)
                    yrs |= dy
                return yrs, False
            return set(), False

        for nid, node in all_nodes.items():
            expr_s = str(node.get("expr") or "")
            owner_pid = node_owner_path[nid]
            owner_yr = path_meta[owner_pid]["target_year"]
            try:
                mul_div_pairs = _extract_mul_div_var_groups(expr_s)
            except FormulaError:
                continue
            reported_pairs: Set[Tuple[str, str]] = set()
            for left_vars, right_vars in mul_div_pairs:
                for lv in left_vars:
                    lyrs, lexempt = _get_direct_years(lv)
                    if not lyrs or lexempt:
                        continue
                    for rv in right_vars:
                        if lv == rv:
                            continue
                        ryrs, rexempt = _get_direct_years(rv)
                        if not ryrs or rexempt:
                            continue
                        if lyrs.isdisjoint(ryrs):
                            pair_key = tuple(sorted((lv, rv)))
                            if pair_key not in reported_pairs:
                                reported_pairs.add(pair_key)
                                add_err(
                                    "RULER2_CROSS_YEAR_MISMATCH",
                                    f"paths.{owner_pid}.nodes.{nid}",
                                    f"尺子 2 跨年硬乘/硬除拦截：节点 `{nid}` 中直接取数变量 `{lv}`（证据年份 {sorted(lyrs)}）与 `{rv}`（证据年份 {sorted(ryrs)}）年份不一致；请先显式外推至同年（如 cagr_project）或填写 `cross_year_exempt_reason` 说明合理性。",
                                )

            # Warn if a historical-year node directly uses evidence from another year
            if isinstance(owner_yr, int) and horizon_years.get(owner_yr) == "historical":
                if "cagr_project" not in expr_s:
                    for v in node_deps.get(nid, []):
                        if v in asmp_map:
                            vyrs, vexempt = _get_direct_years(v)
                            if vyrs and not vexempt and owner_yr not in vyrs:
                                add_warn(
                                    "RULER2_HISTORICAL_YEAR_DRIFT",
                                    f"paths.{owner_pid}.nodes.{nid}",
                                    f"历史年 {owner_yr} 节点 `{nid}` 引用了直接取数变量 `{v}`（证据年份 {sorted(vyrs)}），请在尺子 2 中核验是否需要显式年份调整。",
                                )

    # 7. Triangulation & Adoption Decision audit
    tri = model.get("triangulation")
    if not isinstance(tri, dict):
        add_err("INVALID_TRIANGULATION", "triangulation", "`triangulation` 必须为对象。")
    else:
        thresh = tri.get("divergence_thresholds")
        if thresh is not None:
            if not isinstance(thresh, list) or len(thresh) != 2 or not all(_is_number(x) for x in thresh):
                add_err("INVALID_THRESHOLDS", "triangulation.divergence_thresholds", "`divergence_thresholds` 须为 `[绿灯线, 红灯线]` 两元数字列表。")
            elif not (0.0 < float(thresh[0]) < float(thresh[1])):
                add_err("INVALID_THRESHOLDS_ORDER", "triangulation.divergence_thresholds", "阈值须满足 0 < 绿灯线 < 红灯线（如 [0.20, 0.50]）。")

        rulers = tri.get("four_rulers_audit")
        if not isinstance(rulers, dict):
            add_err("FOUR_RULERS_MISSING", "triangulation.four_rulers_audit", "必须包含 `four_rulers_audit`（4 把尺子全灯必检）。")
        else:
            for rk in ("chain_stage", "time_alignment", "geo_entity", "method_boundary"):
                if not _is_nonempty_str(rulers.get(rk)):
                    if status == "confirmed":
                        add_err("FOUR_RULER_EMPTY", f"triangulation.four_rulers_audit.{rk}", f"定稿态下尺子 `{rk}` 核验结论不可为空。")
                    else:
                        add_warn("FOUR_RULER_PENDING", f"triangulation.four_rulers_audit.{rk}", f"草稿态尺子 `{rk}` 尚待 S4 补齐核验结论。")

        ad = tri.get("adoption_decision")
        if ad is None:
            if status == "confirmed":
                add_err("ADOPTION_MISSING", "triangulation.adoption_decision", "定稿态缺少 `adoption_decision`（至少须确认 `confirmed_by_user: true`）。")
        elif not isinstance(ad, dict):
            add_err("ADOPTION_MISSING", "triangulation.adoption_decision", "`adoption_decision` 必须为对象。")
        else:
            raw_amode = str(ad.get("adoption_mode") or "").strip().lower()
            amode = raw_amode or "interval"
            if amode not in VALID_ADOPTION_MODES:
                add_err("ADOPTION_MODE_INVALID", "triangulation.adoption_decision.adoption_mode", f"`adoption_mode` 必须为 {sorted(VALID_ADOPTION_MODES)} 之一。")
            if status == "confirmed" and ad.get("confirmed_by_user") is not True:
                add_err("UNCONFIRMED_PUBLISH", "triangulation.adoption_decision.confirmed_by_user", "`status: confirmed` 定稿前必须由用户确认（`confirmed_by_user: true`）。")
            if ad.get("red_flag_override") is True:
                if not _is_nonempty_str(ad.get("override_reason")):
                    add_err("RED_FLAG_REASON_MISSING", "triangulation.adoption_decision.override_reason", "真红灯放行（`red_flag_override: true`）必须填写非空 `override_reason` 永久留痕。")
                if amode == "interval":
                    add_err("RED_FLAG_FORBIDS_INTERVAL_AVG", "triangulation.adoption_decision.adoption_mode", "真红灯放行严禁取均值或模糊区间，请明确选择 `single_anchor`（单边采信）或 `dual_caliber`（双口径并列留痕）。")

    # 7b. Multi-year table continuity & historical_series linkage warnings (helps desktop agents catch 2026E step-jumps!)
    th_list = (model.get("market_scope") or {}).get("time_horizon") if isinstance(model.get("market_scope"), dict) else None
    if isinstance(paths, dict) and isinstance(asmp_map, dict) and isinstance(th_list, list):
        h_years = sorted(
            int(h["year"]) for h in th_list
            if isinstance(h, dict) and str(h.get("type", "")).lower() == "historical" and isinstance(h.get("year"), int)
        )
        f_years = sorted(
            int(h["year"]) for h in th_list
            if isinstance(h, dict) and str(h.get("type", "")).lower() == "forecast" and isinstance(h.get("year"), int)
        )
        if h_years and f_years and f_years[-1] > h_years[-1]:
            fcst_yr = f_years[-1]
            fcst_yr_str = str(fcst_yr)
            hist_tiers = set()
            hist_out_ids = set()
            fcst_brefs = set()
            cagr_base_vars = set()
            cagr_rate_vars = set()
            fcst_used_vars = set()
            fcst_path_leaves: List[Tuple[str, str, str]] = []  # (pid, tier, aid)

            for pid, pobj in paths.items():
                if not isinstance(pobj, dict):
                    continue
                tyr = pobj.get("target_year")
                ttier = str(pobj.get("target_tier") or "").upper()
                pnodes = pobj.get("nodes") or []
                out_nid = None
                for n in pnodes:
                    if isinstance(n, dict) and n.get("is_output"):
                        out_nid = n.get("id")
                        break
                if out_nid is None and pnodes and isinstance(pnodes[-1], dict):
                    out_nid = pnodes[-1].get("id")

                if tyr in h_years:
                    hist_tiers.add(ttier)
                    if out_nid:
                        hist_out_ids.add(str(out_nid))
                elif tyr == fcst_yr:
                    for n in pnodes:
                        if not isinstance(n, dict):
                            continue
                        br = n.get("baseline_ref")
                        if _is_nonempty_str(br):
                            fcst_brefs.add(str(br).strip())
                        expr_s = str(n.get("expr") or "").strip()
                        if expr_s:
                            try:
                                tree = parse_dsl_ast(expr_s)
                                body = tree.body
                                if (
                                    isinstance(body, ast.Call)
                                    and isinstance(body.func, ast.Name)
                                    and body.func.id == "cagr_project"
                                    and len(body.args) == 3
                                ):
                                    if isinstance(body.args[0], ast.Name):
                                        cagr_base_vars.add(body.args[0].id)
                                    if isinstance(body.args[1], ast.Name):
                                        cagr_rate_vars.add(body.args[1].id)
                                for v in extract_dsl_vars(expr_s):
                                    fcst_used_vars.add(v)
                                    if v in asmp_map:
                                        fcst_path_leaves.append((pid, ttier, v))
                            except Exception:
                                pass

            for aid, aobj in asmp_map.items():
                if isinstance(aobj, dict) and _is_nonempty_str(aobj.get("baseline_ref")):
                    fcst_brefs.add(str(aobj["baseline_ref"]).strip())

            tiers_with_hist = set()
            if "ACTUAL" in hist_tiers or "TAM" in hist_tiers:
                tiers_with_hist.add("TAM")
            if "ACTUAL_SEGMENT" in hist_tiers or "SAM" in hist_tiers:
                tiers_with_hist.add("SAM")

            warned_share_aids = set()
            for pid, ttier, aid in fcst_path_leaves:
                if aid in warned_share_aids or ttier not in tiers_with_hist or aid in cagr_rate_vars:
                    continue
                aobj = asmp_map.get(aid) or {}
                if not isinstance(aobj, dict):
                    continue
                if str(aobj.get("derivation_type") or "").lower() == "direct":
                    continue
                if _is_nonempty_str(aobj.get("baseline_ref")) or _is_number(aobj.get("baseline_value")):
                    continue
                unit_s = str(aobj.get("unit") or "").strip().lower()
                is_pct = unit_s in ("比例", "%", "pct", "percent", "百分比") or unit_s.endswith(("率", "占比", "份额"))
                if not is_pct:
                    continue
                id_lbl = f"{aid} {aobj.get('label', '')}".lower()
                if fcst_yr_str not in id_lbl:
                    continue
                if any(ex in id_lbl for ex in ("cagr", "增速", "增长率", "scrappage", "报废", "退出率", "折扣", "discount", "税", "tax", "波动")):
                    continue
                if any(kw in id_lbl for kw in ("penetration", "share", "choice", "渗透", "占比", "比例", "份额", "选择")):
                    warned_share_aids.add(aid)
                    add_warn(
                        "FORECAST_SHARE_MISSING_BASELINE",
                        f"assumptions.{aid}",
                        f"预测期结构率/渗透率假设 `{aid}` 未配置 `baseline_ref` 或 `baseline_value`，展开逐年表时将在首年（{h_years[-1] + 1}E）一步跳至 {fcst_yr}E 终值；建议补充基线年实绩实现平滑过渡。",
                    )

            hs = model.get("historical_series")
            if isinstance(hs, dict) and isinstance(hs.get("metrics"), dict):
                for mid in hs["metrics"].keys():
                    ms = str(mid)
                    if ms not in fcst_brefs and ms not in cagr_base_vars and ms not in hist_out_ids and ms not in fcst_used_vars:
                        add_warn(
                            "HIST_METRIC_UNLINKED",
                            f"historical_series.metrics.{ms}",
                            f"`historical_series.metrics.{ms}` 未被任何预测节点/假设通过 `baseline_ref` 或 `cagr_project` 关联，表 1 对应行的历史列将显示为 `—`；建议在对应预测节点（如销量/规模中间节点）补充 `baseline_ref: \"{ms}\"`。",
                        )

    # 8. Changelog check
    changelog = model.get("changelog")
    if not isinstance(changelog, list) or not changelog:
        add_warn("CHANGELOG_EMPTY", "changelog", "建议在 `changelog` 中记录当前版本摘要。")

    summary = {
        "project_id": model.get("project_id"),
        "version": version,
        "status": status,
        "evidence_count": len(ev_map),
        "assumption_count": len(asmp_map),
        "path_count": len(paths) if isinstance(paths, dict) else 0,
        "node_count": len(all_nodes),
        "error_count": len(errors),
        "warning_count": len(warnings),
    }
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }


def _print_human_report(res: Dict[str, Any], model_path: Path) -> None:
    s = res["summary"]
    badge = "PASS" if res["valid"] else "FAIL"
    print(f"[validate_model] {badge} — {model_path}")
    print(
        f"  project={s.get('project_id')} | v{s.get('version')} ({s.get('status')}) | "
        f"evidences={s.get('evidence_count')} | assumptions={s.get('assumption_count')} | "
        f"paths={s.get('path_count')} | nodes={s.get('node_count')}"
    )
    if res["errors"]:
        print(f"  Errors ({len(res['errors'])}):")
        for e in res["errors"]:
            print(f"    [ERROR] {e['code']} @ {e['field']}: {e['message']}")
    if res["warnings"]:
        print(f"  Warnings ({len(res['warnings'])}):")
        for w in res["warnings"]:
            print(f"    [WARN ] {w['code']} @ {w['field']}: {w['message']}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a market-sizing model.yaml SSOT file.")
    parser.add_argument("--model", required=True, help="Path to model.yaml")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)

    model_path = Path(args.model)
    if not model_path.exists():
        err_payload = {
            "valid": False,
            "errors": [{"code": "FILE_NOT_FOUND", "field": "$", "message": f"文件不存在: {model_path}"}],
            "warnings": [],
            "summary": {},
        }
        if args.as_json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"[validate_model] FAIL — 文件不存在: {model_path}", file=sys.stderr)
        return 2

    try:
        model = load_yaml_file(model_path)
    except Exception as exc:
        err_payload = {
            "valid": False,
            "errors": [{"code": "YAML_PARSE_ERROR", "field": "$", "message": str(exc)}],
            "warnings": [],
            "summary": {},
        }
        if args.as_json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"[validate_model] FAIL — YAML 解析失败: {exc}", file=sys.stderr)
        return 2

    res = validate_model(model)
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_human_report(res, model_path)
    return 0 if res["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
