"""Factur-X XML (CII, profile EN 16931) and its embedding into the PDF (R16, D3, D5).

Library choice (D5): drafthorse. It builds the CII XML from a typed model,
validates it against the Factur-X 1.0.07 EN 16931 XSD on serialisation, and
embeds it as "factur-x.xml" with AFRelationship /Alternative, MIME type
text/xml and the Factur-X XMP extension schema (ConformanceLevel "EN 16931").
The `factur-x` package can only embed, not build, so it would need a
second library for the XML. Everything drafthorse-specific stays in this
module, so swapping the library only touches this file.
"""
import hashlib
import io

from drafthorse.models.accounting import ApplicableTradeTax
from drafthorse.models.document import Document
from drafthorse.models.note import IncludedNote
from drafthorse.models.party import TaxRegistration
from drafthorse.models.payment import PaymentMeans, PaymentTerms
from drafthorse.models.tradelines import LineItem
from drafthorse.pdf import attach_xml

GUIDELINE_EN16931 = "urn:cen.eu:en16931:2017"
SCHEMA = "FACTUR-X_EN16931"
LEVEL = "EN 16931"

TYPE_CODE_INVOICE = "380"
PAYMENT_SEPA_CREDIT_TRANSFER = "58"
# VATEX codes (CEF list) accompanying the free-text exemption reason.
VATEX = {"AE": "VATEX-EU-AE"}


def _address(target, address):
    target.line_one = address.street
    if address.addition:
        target.line_two = address.addition
    target.postcode = address.postcode
    target.city_name = address.city
    target.country_id = address.country


def build_xml(invoice, sender, totals):
    """Return the Factur-X XML as bytes (XSD-validated by drafthorse)."""
    doc = Document()
    doc.context.guideline_parameter.id = GUIDELINE_EN16931
    doc.header.id = invoice.number
    doc.header.type_code = TYPE_CODE_INVOICE
    doc.header.issue_date_time = invoice.date
    for text in (invoice.note, invoice.vat_exemption_reason):
        if text:
            note = IncludedNote()
            note.content = text
            doc.header.notes.add(note)

    seller = doc.trade.agreement.seller
    seller.name = sender.name
    _address(seller.address, sender.address)
    if sender.legal_registration_id:
        seller.legal_organization.id = sender.legal_registration_id
    if sender.vat_id:
        seller.tax_registrations.add(TaxRegistration(id=("VA", sender.vat_id)))
    if sender.tax_number:
        seller.tax_registrations.add(TaxRegistration(id=("FC", sender.tax_number)))

    buyer = doc.trade.agreement.buyer
    buyer.name = invoice.recipient.name
    _address(buyer.address, invoice.recipient.address)
    if invoice.recipient.vat_id:
        buyer.tax_registrations.add(TaxRegistration(id=("VA", invoice.recipient.vat_id)))

    settlement = doc.trade.settlement
    if invoice.service_date:
        doc.trade.delivery.event.occurrence = invoice.service_date
    else:
        settlement.period.start, settlement.period.end = invoice.service_period

    settlement.payment_reference = invoice.payment_reference
    settlement.currency_code = invoice.currency

    means = PaymentMeans()
    means.type_code = PAYMENT_SEPA_CREDIT_TRANSFER
    means.payee_account.iban = sender.iban
    means.payee_account.account_name = sender.account_holder
    if sender.bic:
        means.payee_institution.bic = sender.bic
    settlement.payment_means.add(means)

    for group in totals.groups:
        tax = ApplicableTradeTax()
        tax.calculated_amount = group.tax
        tax.type_code = "VAT"
        if group.category != "S":
            tax.exemption_reason = invoice.vat_exemption_reason
            if group.category in VATEX:
                tax.exemption_reason_code = VATEX[group.category]
        tax.basis_amount = group.basis
        tax.category_code = group.category
        tax.rate_applicable_percent = group.rate
        settlement.trade_tax.add(tax)

    terms = PaymentTerms()
    terms.due = invoice.due_date
    settlement.terms.add(terms)

    summation = settlement.monetary_summation
    summation.line_total = totals.net
    summation.tax_basis_total = totals.net
    summation.tax_total = (totals.vat, invoice.currency)
    summation.grand_total = totals.gross
    summation.due_amount = totals.due

    for line in totals.lines:
        item = line.item
        li = LineItem()
        li.document.line_id = str(item.pos)
        li.product.name = item.text
        li.agreement.net.amount = item.unit_price
        li.delivery.billed_quantity = (item.quantity, item.unit_code)
        li.settlement.trade_tax.type_code = "VAT"
        li.settlement.trade_tax.category_code = item.category
        li.settlement.trade_tax.rate_applicable_percent = item.vat_rate
        li.settlement.monetary_summation.total_amount = line.net
        doc.trade.items.add(li)

    return doc.serialize(schema=SCHEMA)


def embed(pdf, xml, metadata=None):
    """Attach xml as factur-x.xml to a PDF/A-3 document (bytes in, bytes out)."""
    return _with_file_id(attach_xml(pdf, xml, level=LEVEL, metadata=metadata))


def _with_file_id(pdf):
    """Add the trailer /ID that PDF/A requires (ISO 19005-3, 6.1.3).

    drafthorse copies the original ID via PdfWriter._ID, which pypdf >= 5 no
    longer reads, so the attached PDF has none. The ID is a hash of the content.
    """
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, ByteStringObject

    writer = PdfWriter(clone_from=io.BytesIO(pdf))
    file_id = ByteStringObject(hashlib.md5(pdf).digest())
    writer._file_identifiers = ArrayObject([file_id, file_id])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
