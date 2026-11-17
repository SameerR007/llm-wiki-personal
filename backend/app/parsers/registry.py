"""Parser registry: picks a parser by file type; unknown types get metadata only."""
from __future__ import annotations

from .base import ParsedDoc, Parser, guess_mime
from .office import CsvParser, DocxParser, PDFParser, PptxParser, XlsxParser
from .text import CodeParser, DataParser, HTMLParserText, MarkdownParser, TextParser

PARSERS: list[Parser] = [
    MarkdownParser(),
    TextParser(),
    CodeParser(),
    PDFParser(),
    DocxParser(),
    XlsxParser(),
    CsvParser(),
    PptxParser(),
    HTMLParserText(),
    DataParser(),
]


def parser_for(path: str) -> Parser | None:
    for p in PARSERS:
        if p.can_parse(path):
            return p
    return None


def parse(path: str, data: bytes) -> ParsedDoc:
    """Parse a file. Unknown types, and files a parser fails on, become metadata-only docs."""
    p = parser_for(path)
    if p is None:
        return ParsedDoc(text="", sections=[], mime=guess_mime(path), parser="metadata",
                         metadata={"note": "no parser for this file type; metadata only"})
    try:
        return p.parse(path, data)
    except Exception as e:  # corrupt or unusual file
        return ParsedDoc(text="", sections=[], mime=guess_mime(path), parser="metadata",
                         metadata={"note": f"{p.name} parser failed: {e}"})
