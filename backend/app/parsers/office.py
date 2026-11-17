"""Parsers for PDF, DOCX, XLSX/CSV and PPTX."""
from __future__ import annotations

import csv
import io
import re

from .base import ParsedDoc, Parser, Table, build_doc, decode


class PDFParser(Parser):
    """Text-based PDFs; detected headings (short title-like lines) start new sections."""

    name = "pdf"
    extensions = (".pdf",)
    _HEADING = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+)?[A-Z][^.!?]{1,70}$")

    def _is_heading(self, line: str) -> bool:
        s = line.strip()
        if not s or len(s) > 70 or not self._HEADING.match(s):
            return False
        words = s.split()
        if len(words) > 9:
            return False
        caps = sum(1 for w in words if w[:1].isupper() or w[:1].isdigit())
        return s.isupper() or caps >= max(1, int(len(words) * 0.6)) or bool(re.match(r"^\d+(\.\d+)*\.?\s", s))

    def parse(self, path, data):
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        parts: list[tuple[str, str, str]] = []
        title, buf = "", []
        for page_no, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            for line in text.splitlines():
                if self._is_heading(line) and buf and any(b.strip() for b in buf):
                    parts.append((title, "\n".join(buf).strip(), "heading" if title else "page"))
                    title, buf = line.strip(), [line.strip()]
                elif self._is_heading(line) and not any(b.strip() for b in buf):
                    title = line.strip()
                    buf.append(line.strip())
                else:
                    buf.append(line)
        if buf:
            parts.append((title, "\n".join(buf).strip(), "heading" if title else "page"))
        meta = {"pages": len(reader.pages)}
        return build_doc(parts, "application/pdf", self.name, metadata=meta)


class DocxParser(Parser):
    name = "docx"
    extensions = (".docx",)

    def parse(self, path, data):
        import docx
        from docx.table import Table as DocxTable
        from docx.text.paragraph import Paragraph

        doc = docx.Document(io.BytesIO(data))
        parts: list[tuple[str, str, str]] = []
        title, buf = "", []

        def flush():
            if buf and "\n".join(buf).strip():
                parts.append((title, "\n".join(buf).strip(), "heading" if title else "text"))

        for child in doc.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                para = Paragraph(child, doc)
                style = (para.style.name if para.style is not None else "") or ""
                text = para.text.strip()
                if style.lower().startswith(("heading", "title")) and text:
                    flush()
                    title, buf = text, [text]
                elif text:
                    buf.append(text)
            elif tag == "tbl":
                table = DocxTable(child, doc)
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    buf.append(" | ".join(cells))
        flush()
        core = doc.core_properties
        meta = {k: v for k, v in {"title": core.title, "author": core.author}.items() if v}
        return build_doc(parts, "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                         self.name, metadata=meta)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _table_blocks(name: str, rows: list[list[str]]) -> list[tuple[str, list[str], list[list[str]]]]:
    """Split rows into blocks separated by empty rows; first row of a block is its header."""
    blocks, cur = [], []
    for r in rows + [[]]:
        if any(c for c in r):
            cur.append(r)
        elif cur:
            blocks.append(cur)
            cur = []
    out = []
    for n, b in enumerate(blocks, start=1):
        width = max(len(r) for r in b)
        b = [r + [""] * (width - len(r)) for r in b]
        label = name if len(blocks) == 1 else f"{name} (block {n})"
        out.append((label, b[0], b[1:]))
    return out


def _tables_to_doc(sheets: list[tuple[str, list[list[str]]]], mime: str, parser: str) -> ParsedDoc:
    parts, tables = [], []
    for sheet_name, rows in sheets:
        for label, header, data_rows in _table_blocks(sheet_name, rows):
            lines = [f"Sheet: {label}", " | ".join(header)] + [" | ".join(r) for r in data_rows]
            tables.append(Table(name=label, headers=header, rows=data_rows, section_index=len(parts)))
            parts.append((label, "\n".join(lines), "sheet"))
    doc = build_doc(parts, mime, parser, structured=True, tables=tables)
    return doc


class XlsxParser(Parser):
    name = "xlsx"
    extensions = (".xlsx", ".xlsm")

    def parse(self, path, data):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheets = []
        for ws in wb.worksheets:
            rows = [[_cell(v) for v in row] for row in ws.iter_rows(values_only=True)]
            sheets.append((ws.title, rows))
        return _tables_to_doc(sheets, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", self.name)


class CsvParser(Parser):
    name = "csv"
    extensions = (".csv", ".tsv")

    def parse(self, path, data):
        text = decode(data)
        delim = "\t" if path.lower().endswith(".tsv") else (csv.Sniffer().sniff(text[:2048]).delimiter if text.strip() else ",")
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)]
        name = path.rsplit("/", 1)[-1]
        return _tables_to_doc([(name, rows)], "text/csv", self.name)


class PptxParser(Parser):
    name = "pptx"
    extensions = (".pptx",)

    def parse(self, path, data):
        from pptx import Presentation

        prs = Presentation(io.BytesIO(data))
        parts = []
        for n, slide in enumerate(prs.slides, start=1):
            title = ""
            if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
                title = slide.shapes.title.text_frame.text.strip()
            texts = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    t = shape.text_frame.text.strip()
                    if t:
                        texts.append(t)
                if getattr(shape, "has_table", False) and shape.has_table:
                    for row in shape.table.rows:
                        texts.append(" | ".join(c.text.strip() for c in row.cells))
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame.text.strip()
                if notes:
                    texts.append("Notes: " + notes)
            parts.append((title or f"Slide {n}", "\n".join(texts), "slide"))
        return build_doc(parts, "application/vnd.openxmlformats-officedocument.presentationml.presentation", self.name)
