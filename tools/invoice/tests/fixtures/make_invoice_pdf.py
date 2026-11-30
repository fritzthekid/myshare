#!/usr/bin/env python3
"""Regenerate tests/fixtures/invoice.pdf: a synthetic ZUGFeRD/Factur-X invoice.

One visible A4 page (the human-readable invoice) plus the embedded
factur-x.xml (copied from test_remittance_differs.xml). No real data.
Not PDF/A-3 conformant - it only serves the extraction tests.

Usage (needs pypdf):  python make_invoice_pdf.py
"""
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import (DecodedStreamObject, DictionaryObject, NameObject)

HERE = Path(__file__).parent
XML = HERE / "test_remittance_differs.xml"
TARGET = HERE / "invoice.pdf"

LINES = [
    (16, "Muster Handwerk GmbH"),
    (10, "Musterstrasse 1, 12345 Musterstadt"),
    (10, ""),
    (10, "Erika Beispiel"),
    (10, ""),
    (14, "Rechnung RE-2026-0042"),
    (10, "Rechnungsdatum: 15.11.2026     Faellig: 15.12.2026"),
    (10, ""),
    (10, "Pos  Bezeichnung              Menge      Einzelpreis   USt     Summe"),
    (10, "  1  Fenster einbauen         2 Stk          450,00   19 %    900,00"),
    (10, "  2  Arbeitszeit Monteur      2 Std           75,00   19 %    150,00"),
    (10, ""),
    (10, "Netto                                                       1.050,00 EUR"),
    (10, "USt 19 %                                                      199,50 EUR"),
    (12, "Zahlbetrag                                      1.249,50 EUR"),
    (10, ""),
    (10, "Bitte ueberweisen an IBAN DE02 1203 0000 0000 2020 51"),
    (10, "Verwendungszweck: Rechnung RE-2026-0042 Fenster"),
    (10, ""),
    (8, "Synthetic test invoice for myshare - no real data. Embedded file: factur-x.xml"),
]


def content_stream():
    ops = ["BT", "/F1 10 Tf", "14 TL", "56 780 Td"]
    for size, line in LINES:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops += [f"/F1 {size} Tf", f"({safe}) Tj", "T*"]
    ops.append("ET")
    s = DecodedStreamObject()
    s.set_data("\n".join(ops).encode("latin-1"))
    return s


def main():
    w = PdfWriter()
    page = w.add_blank_page(width=595, height=842)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Courier"),
        NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(font)}),
    })
    page[NameObject("/Contents")] = w._add_object(content_stream())
    w.add_attachment("factur-x.xml", XML.read_bytes())
    w.add_metadata({"/Title": "Rechnung RE-2026-0042", "/Producer": "myshare make_invoice_pdf.py"})
    with open(TARGET, "wb") as f:
        w.write(f)
    print(f"written: {TARGET}")


if __name__ == "__main__":
    main()
