import io
import json

from app.ingest.chunking import chunk_doc
from app.parsers.registry import parse


def test_markdown_sections_and_offsets():
    text = "# Title\n\nIntro text here that is long enough to stand alone.\n\n## Part A\n\nAlpha body text for the section.\n\n## Part B\n\nBeta body text for the section.\n"
    doc = parse("a.md", text.encode())
    assert [s.title for s in doc.sections] == ["Title", "Part A", "Part B"]
    chunks = chunk_doc(doc)
    for c in chunks:
        assert doc.text[c.start:c.end] == c.text


def test_long_section_split_with_overlap():
    body = " ".join(f"word{i}" for i in range(1200))
    doc = parse("long.md", f"# Big\n\n{body}\n".encode())
    chunks = chunk_doc(doc)
    assert len(chunks) > 1
    for a, b in zip(chunks, chunks[1:]):
        assert b.start < a.end  # small overlap
        assert doc.text[b.start:b.end] == b.text
    assert all(len(c.text) <= 1500 for c in chunks)


def test_python_one_chunk_per_function_and_class():
    src = '"""Mod doc."""\nimport os\n\n\nclass Foo:\n    def m(self):\n        return 1\n\n\ndef bar():\n    return 2\n'
    doc = parse("x.py", src.encode())
    kinds = [(s.title, s.kind) for s in doc.sections]
    assert ("Foo", "class") in kinds and ("bar", "function") in kinds
    assert doc.structured


def test_csv_and_xlsx_blocks():
    doc = parse("t.csv", b"Vendor,Cost\nAcme Corp,100\nBluewave Logistics,200\n")
    assert doc.tables[0].headers == ["Vendor", "Cost"]
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    for r in [["Project", "Owner"], ["Phoenix", "Maria Lopez"], [], ["Dept", "Budget"], ["Eng", 5]]:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    doc = parse("b.xlsx", buf.getvalue())
    assert len(doc.sections) == 2 and all(s.kind == "sheet" for s in doc.sections)


def test_docx_pdf_pptx_html_json_yaml_unknown():
    import docx
    from pptx import Presentation
    from reportlab.pdfgen import canvas

    d = docx.Document()
    d.add_heading("Pricing", level=1)
    d.add_paragraph("EUR 12 per parcel.")
    buf = io.BytesIO()
    d.save(buf)
    doc = parse("a.docx", buf.getvalue())
    assert doc.sections[0].title == "Pricing" and "EUR 12" in doc.text

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(50, 800, "1. Services")
    c.drawString(50, 780, "Acme Corp provides hosting at EUR 50,000 per year.")
    c.save()
    doc = parse("a.pdf", buf.getvalue())
    assert "Acme Corp" in doc.text and doc.sections

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Roadmap"
    s.placeholders[1].text = "Ship Phoenix"
    buf = io.BytesIO()
    prs.save(buf)
    doc = parse("a.pptx", buf.getvalue())
    assert doc.sections[0].kind == "slide" and "Ship Phoenix" in doc.text

    doc = parse("a.html", b"<html><script>x()</script><h1>Head</h1><p>Body text</p></html>")
    assert "x()" not in doc.text and doc.sections[-1].title == "Head"

    doc = parse("a.json", json.dumps({"vendor": "Acme", "cost": 5}).encode())
    assert [s.title for s in doc.sections] == ["vendor", "cost"]
    doc = parse("a.yaml", b"vendor: Acme\ncost: 5\n")
    assert len(doc.sections) == 2

    doc = parse("image.png", b"\x89PNG")
    assert doc.parser == "metadata" and doc.text == ""
