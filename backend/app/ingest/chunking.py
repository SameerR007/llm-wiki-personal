"""Section-based chunking.

Sections come from the parser (headings, slides, sheet blocks, functions/classes).
Only sections longer than `max_chars` are split further, by size, with a small overlap,
at whitespace boundaries. Character offsets into the parsed text are kept.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..parsers.base import ParsedDoc

MAX_CHARS = 1500
OVERLAP = 150
MIN_SECTION = 40  # sections shorter than this are merged into the next one


@dataclass
class Chunk:
    index: int
    title: str
    text: str
    start: int
    end: int
    kind: str
    section_index: int


def chunk_doc(doc: ParsedDoc, max_chars: int = MAX_CHARS, overlap: int = OVERLAP) -> list[Chunk]:
    spans = _merge_small(doc)
    chunks: list[Chunk] = []
    for sec_idx, (title, start, end, kind) in spans:
        for s, e in _split(doc.text, start, end, max_chars, overlap):
            body = doc.text[s:e]
            if body.strip():
                chunks.append(Chunk(len(chunks), title, body, s, e, kind, sec_idx))
    return chunks


def _merge_small(doc: ParsedDoc) -> list[tuple[int, tuple[str, int, int, str]]]:
    out: list[tuple[int, tuple[str, int, int, str]]] = []
    pending = None  # (index, title, start, kind) of a too-small section waiting to merge
    structured_kinds = {"slide", "sheet", "function", "class"}
    for i, sec in enumerate(doc.sections):
        if pending is not None:
            idx, title, start, kind = pending
            out.append((idx, (title, start, sec.end, kind)))
            pending = None
            continue
        size = len(doc.text[sec.start:sec.end].strip())
        if size < MIN_SECTION and sec.kind not in structured_kinds and i + 1 < len(doc.sections):
            pending = (i, sec.title, sec.start, sec.kind)
            continue
        out.append((i, (sec.title, sec.start, sec.end, sec.kind)))
    return out


def _split(text: str, start: int, end: int, max_chars: int, overlap: int) -> list[tuple[int, int]]:
    if end - start <= max_chars:
        return [(start, end)]
    out, s = [], start
    while s < end:
        e = min(end, s + max_chars)
        if e < end:
            # back off to the last paragraph / line / space break in the window
            window = text[s:e]
            for sep in ("\n\n", "\n", ". ", " "):
                cut = window.rfind(sep)
                if cut > max_chars // 2:
                    e = s + cut + len(sep)
                    break
        out.append((s, e))
        if e >= end:
            break
        nxt = e - overlap
        # start the overlap at a word boundary
        sp = text.find(" ", nxt, e)
        s = sp + 1 if 0 <= sp < e else nxt
        if s <= out[-1][0]:
            s = e
    return out
