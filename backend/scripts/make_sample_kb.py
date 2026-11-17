"""Generate the sample knowledge_base/ (fictional company Helios Analytics GmbH).

Run: backend/.venv/bin/python backend/scripts/make_sample_kb.py
Writes Markdown, DOCX, XLSX, PDF and Python files. One pair disagrees on purpose:
vendors/acme_contract.pdf says the Phoenix hosting costs EUR 50,000 per year,
finance/budget_2026.xlsx budgets EUR 48,000.
"""
from __future__ import annotations

from pathlib import Path

KB = Path(__file__).resolve().parents[2] / "knowledge_base"


def write(rel: str, text: str) -> None:
    p = KB / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text.strip() + "\n")


def markdown_files() -> None:
    write("company/overview.md", """
# Helios Analytics GmbH

Helios Analytics GmbH is a 40-person data consultancy based in Munich. It builds
forecasting dashboards for retail clients.

## Leadership

Maria Lopez is the Chief Financial Officer and signs all vendor contracts.
Tom Becker is the Chief Technology Officer and owns the hosting platform.
Priya Nair leads the project management office.

## Active projects

Project Phoenix moves the forecasting platform to managed cloud hosting.
Project Atlas sets up European shipping for hardware sensor kits.
""")
    write("projects/phoenix/status.md", """
# Project Phoenix status report

Owner: Tom Becker. Sponsor: Maria Lopez.

## Summary

Project Phoenix migrates the forecasting platform from our own servers to cloud hosting
provided by Acme Corp. The migration started in February 2026 and is on track.

## Milestones

- Staging environment live on Acme Corp infrastructure (done)
- Production cut-over planned for 15 May 2026
- Decommission old servers in the Munich office by June 2026

## Risks

Kubernetes skills are thin in the team. Tom Becker booked a training with Acme Corp.
""")
    write("projects/atlas/kickoff_notes.md", """
# Project Atlas kickoff notes

Date: 3 March 2026. Location: Berlin offsite.

## Attendees

Priya Nair, Tom Becker, and Jonas Weber from Bluewave Logistics.

## Decisions

Bluewave Logistics will ship sensor kits from the Hamburg warehouse to customers in
Germany and France. Jonas Weber is the account manager at Bluewave Logistics.
Priya Nair owns the rollout and reports to Maria Lopez.

## Next steps

Priya Nair sends the signed shipping agreement to finance by 20 March 2026.
""")


def docx_file() -> None:
    import docx

    d = docx.Document()
    d.add_heading("Shipping Services Agreement", level=1)
    d.add_paragraph("This agreement is made between Helios Analytics GmbH and Bluewave Logistics "
                    "for Project Atlas. It is effective from 1 April 2026 for two years.")
    d.add_heading("Services", level=2)
    d.add_paragraph("Bluewave Logistics ships sensor kits from the Hamburg warehouse to customers in "
                    "Germany and France, with tracking and next-day delivery within Germany.")
    d.add_heading("Pricing", level=2)
    d.add_paragraph("The flat fee is EUR 12 per parcel, invoiced monthly. The minimum volume is "
                    "500 parcels per month.")
    t = d.add_table(rows=3, cols=2)
    for r, (a, b) in enumerate([("Item", "Price"), ("Parcel within Germany", "EUR 12"), ("Parcel to France", "EUR 18")]):
        t.cell(r, 0).text, t.cell(r, 1).text = a, b
    d.add_heading("Contacts", level=2)
    d.add_paragraph("Account manager: Jonas Weber, Bluewave Logistics. Signed for Helios Analytics GmbH by Maria Lopez.")
    p = KB / "vendors/bluewave_agreement.docx"
    p.parent.mkdir(parents=True, exist_ok=True)
    d.save(p)


def xlsx_file() -> None:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget 2026"
    rows = [
        ["Project", "Vendor", "Item", "Annual cost (EUR)", "Owner"],
        ["Project Phoenix", "Acme Corp", "Cloud hosting", 48000, "Maria Lopez"],
        ["Project Phoenix", "Acme Corp", "Kubernetes training", 6000, "Tom Becker"],
        ["Project Atlas", "Bluewave Logistics", "Shipping", 72000, "Priya Nair"],
        [],
        ["Department", "Headcount", "Budget (EUR)"],
        ["Engineering", 18, 1900000],
        ["Finance", 4, 380000],
    ]
    for r in rows:
        ws.append(r)
    p = KB / "finance/budget_2026.xlsx"
    p.parent.mkdir(parents=True, exist_ok=True)
    wb.save(p)


def pdf_file() -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    p = KB / "vendors/acme_contract.pdf"
    p.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(p), pagesize=A4)
    y = 800
    lines = [
        ("Hosting Services Contract", 14),
        ("", 10),
        ("1. Parties", 12),
        ("This contract is between Helios Analytics GmbH and Acme Corp.", 10),
        ("", 10),
        ("2. Services", 12),
        ("Acme Corp will provide cloud hosting for Project Phoenix at EUR 50,000 per year.", 10),
        ("The service includes managed Kubernetes, backups and 24/7 support.", 10),
        ("", 10),
        ("3. Term", 12),
        ("The contract is effective from 1 February 2026 and runs for three years.", 10),
        ("", 10),
        ("4. Signatures", 12),
        ("Signed by Maria Lopez for Helios Analytics GmbH and by Daniel Kim for Acme Corp.", 10),
    ]
    for text, size in lines:
        c.setFont("Helvetica-Bold" if size > 10 else "Helvetica", size)
        if text:
            c.drawString(60, y, text)
        y -= 18
    c.showPage()
    c.save()


def code_file() -> None:
    write("engineering/invoice_parser.py", '''
"""Parse vendor invoices for the finance team.

Supports invoices from Acme Corp (hosting) and Bluewave Logistics (shipping).
"""
from dataclasses import dataclass


@dataclass
class Invoice:
    """One vendor invoice line."""

    vendor: str
    amount_eur: float
    project: str


def parse_line(line: str) -> Invoice:
    """Parse 'vendor;amount;project' into an Invoice."""
    vendor, amount, project = line.split(";")
    return Invoice(vendor.strip(), float(amount), project.strip())


def total_for_vendor(invoices: list[Invoice], vendor: str) -> float:
    """Sum invoice amounts for one vendor, e.g. Acme Corp."""
    return sum(i.amount_eur for i in invoices if i.vendor == vendor)
''')


if __name__ == "__main__":
    markdown_files()
    docx_file()
    xlsx_file()
    pdf_file()
    code_file()
    print("sample knowledge base written to", KB)
