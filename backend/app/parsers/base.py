"""Parser interface, parsed-document model and registry."""
from __future__ import annotations

import mimetypes
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import PurePosixPath


@dataclass
class Section:
    """A span of ParsedDoc.text: [start, end). `kind` is heading|slide|sheet|function|class|page|text|key."""

    title: str
    start: int
    end: int
    kind: str = "text"


@dataclass
class Table:
    """A table block (spreadsheets) for structured mentions: header row + data rows."""

    name: str
    headers: list[str]
    rows: list[list[str]]
    section_index: int


@dataclass
class ParsedDoc:
    text: str
    sections: list[Section]
    mime: str
    parser: str
    structured: bool = False  # True -> mentions come from structure, no LLM
    symbols: list[dict] = field(default_factory=list)  # code: [{name, kind, section_index}]
    tables: list[Table] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


class Parser(ABC):
    name = "base"
    extensions: tuple[str, ...] = ()

    def can_parse(self, path: str) -> bool:
        return PurePosixPath(path).suffix.lower() in self.extensions

    @abstractmethod
    def parse(self, path: str, data: bytes) -> ParsedDoc: ...


def guess_mime(path: str) -> str:
    mime, _ = mimetypes.guess_type(path)
    return mime or "application/octet-stream"


def decode(data: bytes) -> str:
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def build_doc(parts: list[tuple[str, str, str]], mime: str, parser: str, sep: str = "\n\n", **kw) -> ParsedDoc:
    """Join (title, body, kind) parts into one text and record each part's offsets."""
    text, sections, pos = "", [], 0
    for title, body, kind in parts:
        if not body.strip():
            continue
        if text:
            text += sep
            pos = len(text)
        text += body
        sections.append(Section(title=title, start=pos, end=len(text), kind=kind))
    return ParsedDoc(text=text, sections=sections, mime=mime, parser=parser, **kw)
