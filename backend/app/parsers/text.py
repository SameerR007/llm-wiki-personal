"""Parsers for plain text, Markdown, code, HTML, JSON and YAML."""
from __future__ import annotations

import ast
import json
import re
from html.parser import HTMLParser

import yaml

from .base import ParsedDoc, Parser, Section, build_doc, decode, guess_mime


class TextParser(Parser):
    name = "text"
    extensions = (".txt", ".text", ".log", ".rst")

    _HEADING = re.compile(r"^(?:[A-Z0-9][A-Z0-9 &/\-]{2,60}|\d+(?:\.\d+)*\.?\s+\S.{0,60})$")

    def parse(self, path, data):
        text = decode(data)
        sections: list[Section] = []
        start, title = 0, ""
        offset = 0
        for line in text.splitlines(keepends=True):
            stripped = line.strip()
            if stripped and self._HEADING.match(stripped) and offset > start:
                sections.append(Section(title, start, offset, "heading" if title else "text"))
                start, title = offset, stripped
            elif stripped and self._HEADING.match(stripped) and offset == start:
                title = stripped
            offset += len(line)
        sections.append(Section(title, start, len(text), "heading" if title else "text"))
        return ParsedDoc(text=text, sections=[s for s in sections if text[s.start:s.end].strip()],
                         mime=guess_mime(path) if not path.endswith(".rst") else "text/x-rst", parser=self.name)


class MarkdownParser(Parser):
    name = "markdown"
    extensions = (".md", ".markdown", ".mdx")
    _HEADING = re.compile(r"^(#{1,6})\s+(.*)$")

    def parse(self, path, data):
        text = decode(data)
        sections: list[Section] = []
        start, title, offset, in_code = 0, "", 0, False
        for line in text.splitlines(keepends=True):
            if line.lstrip().startswith("```"):
                in_code = not in_code
            m = None if in_code else self._HEADING.match(line.rstrip("\n"))
            if m:
                if offset > start and text[start:offset].strip():
                    sections.append(Section(title, start, offset, "heading" if title else "text"))
                start, title = offset, m.group(2).strip()
            offset += len(line)
        if text[start:].strip():
            sections.append(Section(title, start, len(text), "heading" if title else "text"))
        return ParsedDoc(text=text, sections=sections, mime="text/markdown", parser=self.name)


CODE_EXTENSIONS = (".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rb", ".rs", ".c", ".h",
                   ".cpp", ".hpp", ".cs", ".php", ".swift", ".kt", ".scala", ".sh", ".sql")


class CodeParser(Parser):
    """One section per top-level function or class (Python via ast, others via regex)."""

    name = "code"
    extensions = CODE_EXTENSIONS
    _DEF = re.compile(
        r"^(?:export\s+)?(?:async\s+)?(?:public\s+|private\s+|static\s+)*"
        r"(function|class|def|func|fn|interface|struct|impl|module|CREATE\s+TABLE)\s+([A-Za-z_][\w]*)",
        re.IGNORECASE,
    )

    def parse(self, path, data):
        text = decode(data)
        if path.endswith(".py"):
            try:
                return self._parse_python(path, text)
            except SyntaxError:
                pass
        return self._parse_regex(path, text)

    def _line_offsets(self, text):
        offs, pos = [0], 0
        for line in text.splitlines(keepends=True):
            pos += len(line)
            offs.append(pos)
        return offs

    def _parse_python(self, path, text):
        tree = ast.parse(text)
        offs = self._line_offsets(text)
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        sections, symbols = [], []
        first = (min(n.lineno for n in nodes) - 1) if nodes else len(offs) - 1
        first_start = min([first] + [d.lineno - 1 for n in nodes for d in n.decorator_list]) if nodes else first
        if text[: offs[first_start]].strip():
            sections.append(Section("module", 0, offs[first_start], "text"))
        for n in nodes:
            start_line = min([n.lineno] + [d.lineno for d in n.decorator_list]) - 1
            end_line = getattr(n, "end_lineno", n.lineno)
            kind = "class" if isinstance(n, ast.ClassDef) else "function"
            symbols.append({"name": n.name, "kind": kind, "section_index": len(sections)})
            sections.append(Section(n.name, offs[start_line], offs[min(end_line, len(offs) - 1)], kind))
        return ParsedDoc(text=text, sections=sections, mime="text/x-python", parser=self.name,
                         structured=True, symbols=symbols)

    def _parse_regex(self, path, text):
        sections, symbols = [], []
        start, title, kind, offset = 0, "preamble", "text", 0
        for line in text.splitlines(keepends=True):
            m = self._DEF.match(line)
            if m:
                if offset > start and text[start:offset].strip():
                    sections.append(Section(title, start, offset, kind))
                kind = "class" if m.group(1).lower() in {"class", "interface", "struct", "impl"} else "function"
                start, title = offset, m.group(2)
                symbols.append({"name": title, "kind": kind, "section_index": len(sections)})
            offset += len(line)
        if text[start:].strip():
            sections.append(Section(title, start, len(text), kind))
        return ParsedDoc(text=text, sections=sections, mime=guess_mime(path) if guess_mime(path) != "application/octet-stream" else "text/plain",
                         parser=self.name, structured=True, symbols=symbols)


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[tuple[str, list[str]]] = [("", [])]
        self._skip = 0
        self._heading: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._heading = []
        elif tag in ("p", "br", "li", "tr", "div"):
            self.parts[-1][1].append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6") and self._heading is not None:
            title = " ".join("".join(self._heading).split())
            self.parts.append((title, [title, "\n"]))
            self._heading = None
        elif tag in ("td", "th"):
            self.parts[-1][1].append(" | ")

    def handle_data(self, data):
        if self._skip:
            return
        if self._heading is not None:
            self._heading.append(data)
        else:
            self.parts[-1][1].append(data)


class HTMLParserText(Parser):
    name = "html"
    extensions = (".html", ".htm")

    def parse(self, path, data):
        p = _HTMLText()
        p.feed(decode(data))
        parts = []
        for title, chunks in p.parts:
            body = re.sub(r"[ \t]+", " ", "".join(chunks))
            body = re.sub(r"\n\s*\n+", "\n", body).strip()
            parts.append((title, body, "heading" if title else "text"))
        return build_doc(parts, "text/html", self.name)


class DataParser(Parser):
    """JSON and YAML: one section per top-level key (or list item)."""

    name = "data"
    extensions = (".json", ".yaml", ".yml")

    def parse(self, path, data):
        raw = decode(data)
        is_json = path.lower().endswith(".json")
        try:
            obj = json.loads(raw) if is_json else yaml.safe_load(raw)
        except Exception:
            return ParsedDoc(text=raw, sections=[Section("", 0, len(raw))] if raw.strip() else [],
                             mime="application/json" if is_json else "application/yaml", parser=self.name)
        if isinstance(obj, dict):
            items = list(obj.items())
        elif isinstance(obj, list):
            items = [(f"[{i}]", v) for i, v in enumerate(obj)]
        else:
            items = [("value", obj)]
        parts = []
        for key, value in items:
            if is_json:
                body = f"{key}: " + json.dumps(value, indent=2, ensure_ascii=False, default=str)
            else:
                body = yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True).strip()
            parts.append((str(key), body, "key"))
        return build_doc(parts, "application/json" if is_json else "application/yaml", self.name, sep="\n")
