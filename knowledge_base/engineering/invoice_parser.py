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
