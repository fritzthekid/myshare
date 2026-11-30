#!/usr/bin/env python3
"""Read a ZUGFeRD/Factur-X invoice (CII XML, plain or embedded in the PDF), print header
data and line items, and optionally create a bank transfer QR code (GiroCode / EPC QR) from it.

Usage:
    invoice_reader.py invoice.pdf                           # XML is taken from the PDF (needs: pip install pypdf)
    invoice_reader.py invoice.pdf --save-xml factur-x.xml   # additionally save the embedded XML
    invoice_reader.py factur-x.xml                          # human-readable output
    invoice_reader.py factur-x.xml --csv                    # line items as CSV (stdout)
    invoice_reader.py invoice.pdf --json                    # everything as JSON (used by webshare)
    invoice_reader.py factur-x.xml --girocode               # EPC text for the transfer (stdout)
    invoice_reader.py factur-x.xml --girocode-png qr.png    # GiroCode as PNG (needs: pip install segno)

The GiroCode is only valid for SEPA credit transfers in EUR. Before paying, compare
payee, IBAN and amount in the banking app against the invoice.
"""
import argparse
import csv
import json
import logging
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from lxml import etree

# EPC069-12: total size at most 331 bytes, name 70 characters, remittance info 140 characters.
EPC_MAX_BYTES = 331
EPC_MAX_NAME = 70
EPC_MAX_REMITTANCE = 140
EPC_MAX_AMOUNT = Decimal("999999999.99")

# Names of the embedded XML: Factur-X / ZUGFeRD 2.x, ZUGFeRD 1.0, ZUGFeRD 2.x XRechnung profile.
EMBEDDED_XML_NAMES = ("factur-x.xml", "zugferd-invoice.xml", "xrechnung.xml")

# The XML may come from an untrusted PDF: no entity expansion, no network access.
XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)


class GiroCodeError(ValueError):
    """No valid GiroCode can be built from the invoice data."""


def norm(s):
    """Collapse whitespace and line breaks into single spaces."""
    return " ".join(s.split())


def ln(name):
    return f"*[local-name()='{name}']"


def find(node, *path):
    """First element along a path of local names (namespaces ignored)."""
    xp = "/".join(ln(p) for p in path)
    r = node.xpath(xp)
    return r[0] if r else None


def text(node, *path):
    e = find(node, *path) if path else node
    return norm(e.text) if e is not None and e.text else None


def deep(node, name):
    """First descendant element with this local name."""
    r = node.xpath(f".//{ln(name)}")
    return r[0] if r else None


def deep_text(node, name):
    e = deep(node, name)
    return norm(e.text) if e is not None and e.text else None


# --------------------------------------------------------------------------- PDF -> XML

def is_pdf(path):
    with open(path, "rb") as f:
        return f.read(5) == b"%PDF-"


def xml_from_pdf(path):
    """Return the embedded invoice XML (bytes) of a ZUGFeRD/Factur-X PDF."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise SystemExit("Reading PDFs requires pypdf: pip install pypdf") from None
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)   # our own message is enough
    try:
        attachments = PdfReader(path).attachments      # name -> list of contents
    except Exception as e:                             # pypdf raises many different types
        raise SystemExit(f"{path} could not be read as PDF: {e}") from None
    if not attachments:
        raise SystemExit(f"{path} has no embedded files - not a ZUGFeRD/Factur-X PDF.")
    by_lower = {name.lower(): name for name in attachments}
    for name in EMBEDDED_XML_NAMES:
        if name in by_lower:
            return attachments[by_lower[name]][0]
    xml_names = [name for name in attachments if name.lower().endswith(".xml")]
    if len(xml_names) == 1:
        return attachments[xml_names[0]][0]
    raise SystemExit(f"{path}: no unique invoice XML among the embedded files: "
                     f"{', '.join(sorted(attachments))}")


def load_xml(path):
    """Invoice XML as bytes, from a PDF (embedded file) or an XML file."""
    return xml_from_pdf(path) if is_pdf(path) else Path(path).read_bytes()


# --------------------------------------------------------------------------- XML -> data

def read_invoice(path):
    return parse_invoice(load_xml(path))


def parse_invoice(data):
    try:
        root = etree.fromstring(data, XML_PARSER)
    except etree.XMLSyntaxError as e:
        raise SystemExit(f"Neither a PDF nor valid XML: {e}") from None
    if etree.QName(root).localname != "CrossIndustryInvoice":
        raise SystemExit(
            f"Root element is {etree.QName(root).localname}, expected CrossIndustryInvoice "
            "(UBL XRechnung is not supported by this script)."
        )

    header = {
        "profile": deep_text(find(root, "ExchangedDocumentContext"), "ID"),
        "number": text(root, "ExchangedDocument", "ID"),
        "date": deep_text(find(root, "ExchangedDocument"), "DateTimeString"),
        "seller": text(root, "SupplyChainTradeTransaction", "ApplicableHeaderTradeAgreement",
                       "SellerTradeParty", "Name"),
        "buyer": text(root, "SupplyChainTradeTransaction", "ApplicableHeaderTradeAgreement",
                      "BuyerTradeParty", "Name"),
    }
    settle = find(root, "SupplyChainTradeTransaction", "ApplicableHeaderTradeSettlement")
    totals = find(settle, "SpecifiedTradeSettlementHeaderMonetarySummation")
    terms = find(settle, "SpecifiedTradePaymentTerms")

    # Only the payee's account (credit transfer). A payer's direct debit account
    # (PayerPartyDebtorFinancialAccount) must never be taken as a transfer target.
    account = deep(settle, "PayeePartyCreditorFinancialAccount")
    institution = deep(settle, "PayeeSpecifiedCreditorFinancialInstitution")
    account_holder = (
        (text(account, "AccountName") if account is not None else None)   # BT-85
        or text(settle, "PayeeTradeParty", "Name")                        # BT-59
        or header["seller"]                                               # BT-27
    )

    header.update({
        "currency": text(settle, "InvoiceCurrencyCode"),
        "account_holder": account_holder,
        "iban": deep_text(account, "IBANID") if account is not None else None,
        "bic": deep_text(institution, "BICID") if institution is not None else None,
        # Remittance information (EN 16931 BT-83). If missing it stays None and is
        # NOT silently replaced by the invoice number here.
        "remittance": text(settle, "PaymentReference"),
        "due_date": deep_text(terms, "DateTimeString") if terms is not None else None,
        "net": text(totals, "TaxBasisTotalAmount"),
        "tax": text(totals, "TaxTotalAmount"),
        "gross": text(totals, "GrandTotalAmount"),
        "amount_due": text(totals, "DuePayableAmount"),
    })

    items = []
    for item in root.xpath(f".//{ln('IncludedSupplyChainTradeLineItem')}"):
        qty_el = deep(item, "BilledQuantity")
        line_doc = find(item, "AssociatedDocumentLineDocument")
        agreement = find(item, "SpecifiedLineTradeAgreement")
        items.append({
            "pos": deep_text(line_doc, "LineID") if line_doc is not None else None,
            "description": text(item, "SpecifiedTradeProduct", "Name"),
            "quantity": norm(qty_el.text) if qty_el is not None and qty_el.text else None,
            "unit": qty_el.get("unitCode") if qty_el is not None else None,
            "unit_price": deep_text(agreement, "ChargeAmount") if agreement is not None else None,
            "vat_percent": deep_text(item, "RateApplicablePercent"),
            "total": deep_text(item, "LineTotalAmount"),
        })
    return header, items


# --------------------------------------------------------------------------- GiroCode

def iban_valid(iban):
    """Check digits according to ISO 13616 (modulo 97)."""
    if not (15 <= len(iban) <= 34) or not iban.isalnum():
        return False
    rearranged = iban[4:] + iban[:4]
    number = "".join(str(int(c, 36)) for c in rearranged)
    return int(number) % 97 == 1


def _truncate(value, maximum, label, warn):
    if len(value) > maximum:
        warn(f"Warning: {label} has {len(value)} characters and is truncated to {maximum}.")
        return value[:maximum]
    return value


def girocode_payload(header, warn=lambda msg: print(msg, file=sys.stderr)):
    """Build the EPC QR text (version 002, UTF-8, SEPA credit transfer) from the header data.

    Raises GiroCodeError if the data is insufficient or invalid.
    """
    iban = (header.get("iban") or "").replace(" ", "").upper()
    if not iban:
        raise GiroCodeError("No transfer account (payee IBAN) in the XML.")
    if not iban_valid(iban):
        raise GiroCodeError(f"The IBAN {iban} has invalid check digits.")

    if header.get("currency") != "EUR":
        raise GiroCodeError(
            f"Currency is {header.get('currency')!r}, SEPA credit transfers only exist in EUR.")

    try:
        amount = Decimal(header.get("amount_due") or "")
    except InvalidOperation:
        raise GiroCodeError("No readable amount due (DuePayableAmount) in the XML.") from None
    if amount != amount.quantize(Decimal("0.01")):
        raise GiroCodeError(f"Amount due {amount} has more than two decimal places.")
    if not (Decimal("0.01") <= amount <= EPC_MAX_AMOUNT):
        raise GiroCodeError(f"Amount due {amount} is outside 0.01 to 999999999.99.")

    name = header.get("account_holder")
    if not name:
        raise GiroCodeError("No payee name in the XML.")
    name = _truncate(name, EPC_MAX_NAME, "Payee name", warn)

    remittance = header.get("remittance")
    if not remittance:
        remittance = header.get("number")
        if not remittance:
            raise GiroCodeError("Neither remittance information nor invoice number in the XML.")
        warn("Note: PaymentReference is missing, using the invoice number as remittance information.")
    remittance = _truncate(remittance, EPC_MAX_REMITTANCE, "Remittance information", warn)

    bic = (header.get("bic") or "").replace(" ", "").upper()

    lines = [
        "BCD",                      # service tag
        "002",                      # version (BIC optional)
        "1",                        # character set: UTF-8
        "SCT",                      # SEPA Credit Transfer
        bic,
        name,
        iban,
        f"EUR{amount:.2f}",
        "",                         # purpose code (empty)
        "",                         # structured reference (empty; only one of the two lines)
        remittance,                 # unstructured remittance information
    ]
    payload = "\n".join(lines)
    size = len(payload.encode("utf-8"))
    if size > EPC_MAX_BYTES:
        raise GiroCodeError(f"The GiroCode text is {size} bytes, at most {EPC_MAX_BYTES} are allowed.")
    return payload


def girocode_png(payload, target):
    try:
        import segno
    except ImportError:
        raise SystemExit("--girocode-png requires segno: pip install segno") from None
    qr = segno.make(payload, error="M", encoding="utf-8", micro=False)
    qr.save(target, kind="png", scale=8, border=4)


# --------------------------------------------------------------------------- CLI

def as_json(header, items):
    """Header, line items and GiroCode text (or the reason why there is none) as a dict."""
    warnings = []
    try:
        payload, error = girocode_payload(header, warn=warnings.append), None
    except GiroCodeError as e:
        payload, error = None, str(e)
    return {"header": header, "items": items, "girocode": payload,
            "girocode_error": error, "warnings": warnings}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read a ZUGFeRD/Factur-X (CII) invoice")
    ap.add_argument("invoice", help="ZUGFeRD/Factur-X PDF or the factur-x.xml itself")
    ap.add_argument("--save-xml", metavar="FILE", help="also save the (embedded) invoice XML")
    ap.add_argument("--csv", action="store_true", help="print line items as CSV")
    ap.add_argument("--json", action="store_true",
                    help="print header, line items and GiroCode text as JSON")
    ap.add_argument("--girocode", action="store_true", help="print the EPC text for the transfer")
    ap.add_argument("--girocode-png", metavar="FILE", help="write the GiroCode as PNG")
    args = ap.parse_args(argv)
    if sum(map(bool, (args.csv, args.json, args.girocode or args.girocode_png))) > 1:
        ap.error("--csv, --json and --girocode/--girocode-png are mutually exclusive")

    data = load_xml(args.invoice)
    if args.save_xml:
        Path(args.save_xml).write_bytes(data)
        print(f"XML written: {args.save_xml}", file=sys.stderr)
    header, items = parse_invoice(data)

    if args.json:
        json.dump(as_json(header, items), sys.stdout, ensure_ascii=False, indent=2)
        print()
        return

    if args.girocode or args.girocode_png:
        try:
            payload = girocode_payload(header)
        except GiroCodeError as e:
            raise SystemExit(f"No GiroCode possible: {e}") from None
        if args.girocode:
            print(payload)
        if args.girocode_png:
            girocode_png(payload, args.girocode_png)
            print(f"PNG written: {args.girocode_png}", file=sys.stderr)
        return

    if args.csv:
        w = csv.DictWriter(sys.stdout, fieldnames=list(items[0]) if items else ["pos"])
        w.writeheader()
        w.writerows(items)
        return

    for k, v in header.items():
        print(f"{k:17} {v}")
    print()
    for p in items:
        print(f"{p['pos']:>3}  {p['description']}  {p['quantity']} {p['unit']} x {p['unit_price']}"
              f"  ({p['vat_percent']} %)  = {p['total']}")
    print(f"\n{len(items)} line items")


if __name__ == "__main__":
    main()
