"""Command line: invoice build INVOICE.yaml [--sender ...] [--template ...] [-o DIR] (R21-R23)."""
import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

DEFAULT_TEMPLATE = Path(__file__).resolve().parent.parent / "template"


def output_stem(number):
    """File name stem for an invoice number: 'invoice-<number>', unsafe characters as '_'."""
    return "invoice-" + re.sub(r"[^A-Za-z0-9._-]+", "_", number).strip("._")


def _write_atomic(path, data, force):
    """Write via a temp file in the same directory; never leaves a partial file (R21)."""
    if path.exists() and not force:
        raise SystemExit(f"{path} already exists - use --force to overwrite it")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        umask = os.umask(0)                 # mkstemp creates 0600; use the normal mode
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def build(args):
    # Imported here so `invoice --help` works without the heavy dependencies.
    import invoice_reader

    from . import calc, facturx, render, schema

    sender_path = args.sender or Path(args.invoice).parent / "sender.yaml"
    try:
        invoice, sender = schema.load(args.invoice, sender_path)
    except schema.InvoiceError as e:
        print("Invoice not built, please fix:", file=sys.stderr)
        for line in e.errors:
            print(f"  {line}", file=sys.stderr)
        return 1

    if not sender.vat_id and not sender.legal_registration_id:
        print("Warning: without vat_id or legal_registration_id in the sender file, "
              "EN 16931 validators report BR-CO-26 (seller identification).", file=sys.stderr)

    totals = calc.compute(invoice.items)

    girocode_png = None
    if args.girocode:
        if invoice.currency != "EUR":                         # R6
            print(f"No GiroCode possible: currency is {invoice.currency}, "
                  "SEPA credit transfers need EUR.", file=sys.stderr)
            return 1
        header = {"iban": sender.iban, "bic": sender.bic, "currency": invoice.currency,
                  "amount_due": str(totals.due), "account_holder": sender.account_holder,
                  "remittance": invoice.payment_reference, "number": invoice.number}
        try:
            payload = invoice_reader.girocode_payload(header)    # same function as the reader
        except invoice_reader.GiroCodeError as e:
            print(f"No GiroCode possible: {e}", file=sys.stderr)
            return 1
        import segno
        import io
        buf = io.BytesIO()
        segno.make(payload, error="M", encoding="utf-8", micro=False).save(
            buf, kind="png", scale=10, border=4)
        girocode_png = buf.getvalue()

    out_dir = Path(args.output) if args.output else Path(args.invoice).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = args.name or output_stem(invoice.number)
    pdf_path = out_dir / f"{stem}.pdf"
    xml_path = out_dir / f"{stem}.xml"
    for path in [pdf_path] + ([xml_path] if args.keep_xml else []):   # R23, before any work
        if path.exists() and not args.force:
            print(f"{path} already exists - use --force to overwrite it", file=sys.stderr)
            return 1

    xml = facturx.build_xml(invoice, sender, totals)
    pdf = render.render_pdf(invoice, sender, totals, Path(args.template), girocode_png)
    metadata = {
        "author": sender.name,
        "title": f"Rechnung {invoice.number}",
        "subject": f"Rechnung {invoice.number} vom {invoice.date.isoformat()} an "
                   f"{invoice.recipient.name}",
        "keywords": "Factur-X, ZUGFeRD, Rechnung",
        "creator": "myshare invoicegen",
    }
    pdf = facturx.embed(pdf, xml, metadata)

    _write_atomic(pdf_path, pdf, args.force)
    print(f"written: {pdf_path}")
    if args.keep_xml:
        _write_atomic(xml_path, xml, args.force)
        print(f"written: {xml_path}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="invoice",
        description="Generate a ZUGFeRD/Factur-X (EN 16931) invoice PDF from YAML.")
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build the PDF (with embedded factur-x.xml) for one invoice")
    b.add_argument("invoice", help="invoice YAML file, e.g. invoice-2026-007.yaml")
    b.add_argument("--sender", type=Path,
                   help="sender YAML (default: sender.yaml next to the invoice file)")
    b.add_argument("--template", default=DEFAULT_TEMPLATE,
                   help=f"template directory (default: {DEFAULT_TEMPLATE})")
    b.add_argument("-o", "--output", metavar="DIR",
                   help="output directory (default: directory of the invoice file)")
    b.add_argument("--name", metavar="STEM",
                   help="output file name without extension (default: invoice-<number>)")
    b.add_argument("--keep-xml", action="store_true", help="also write the XML as a separate file")
    b.add_argument("--girocode", action="store_true", help="put a GiroCode in the payment block")
    b.add_argument("--force", action="store_true", help="overwrite existing output files")
    args = ap.parse_args(argv)
    return build(args)
