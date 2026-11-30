"""Tests for the GiroCode in invoice_reader.py (synthetic invoices, no real data)."""
import subprocess
import sys
from pathlib import Path

import pytest

import invoice_reader as ir

FIXTURES = Path(__file__).parent / "fixtures"
SCRIPT = Path(__file__).parent.parent / "invoice_reader.py"


def header(**kw):
    base = dict(iban="DE02120300000000202051", currency="EUR", amount_due="1249.50",
                account_holder="Muster Handwerk GmbH", remittance="Rechnung RE-1",
                number="RE-1", bic=None)
    base.update(kw)
    return base


def lines(h=None, **kw):
    return ir.girocode_payload(h or header(**kw), warn=lambda m: None).split("\n")


def test_structure_and_header_lines():
    z = lines()
    assert z[:4] == ["BCD", "002", "1", "SCT"]
    assert z[4] == ""                       # BIC optional in version 002
    assert z[5] == "Muster Handwerk GmbH"
    assert z[6] == "DE02120300000000202051"
    assert z[7] == "EUR1249.50"
    assert z[8] == "" and z[9] == ""        # purpose code, structured reference empty
    assert z[10] == "Rechnung RE-1"
    assert len(z) == 11


def test_bic_is_taken_over():
    assert lines(bic="bevodebb")[4] == "BEVODEBB"


def test_amount_always_two_decimals():
    assert lines(amount_due="5")[7] == "EUR5.00"
    assert lines(amount_due="2677.5")[7] == "EUR2677.50"


@pytest.mark.parametrize("amount", ["0", "-5.00", "abc", "", None, "10.123", "1000000000.00"])
def test_invalid_amount(amount):
    with pytest.raises(ir.GiroCodeError):
        lines(amount_due=amount)


def test_missing_iban():
    with pytest.raises(ir.GiroCodeError, match="IBAN"):
        lines(iban=None)


def test_iban_with_wrong_check_digits():
    with pytest.raises(ir.GiroCodeError, match="check digits"):
        lines(iban="DE02120300000000202052")


def test_iban_with_spaces_is_normalized():
    assert lines(iban="DE02 1203 0000 0000 2020 51")[6] == "DE02120300000000202051"


def test_eur_only():
    with pytest.raises(ir.GiroCodeError, match="EUR"):
        lines(currency="CHF")


def test_remittance_falls_back_to_number_with_warning():
    messages = []
    p = ir.girocode_payload(header(remittance=None), warn=messages.append)
    assert p.split("\n")[10] == "RE-1"
    assert messages and "PaymentReference" in messages[0]


def test_neither_remittance_nor_number():
    with pytest.raises(ir.GiroCodeError):
        lines(remittance=None, number=None)


def test_name_truncated_to_70_with_warning():
    messages = []
    p = ir.girocode_payload(header(account_holder="X" * 90), warn=messages.append)
    assert p.split("\n")[5] == "X" * 70
    assert messages


def test_remittance_truncated_to_140():
    assert lines(remittance="Z" * 200)[10] == "Z" * 140


def test_maximum_size_ascii_fits():
    p = ir.girocode_payload(header(account_holder="A" * 70, remittance="B" * 140, bic="BEVODEBB"),
                            warn=lambda m: None)
    assert len(p.encode("utf-8")) <= ir.EPC_MAX_BYTES


def test_oversized_text_with_umlauts_is_rejected_not_cut():
    # 70 + 140 umlauts = 2 bytes per character -> over 331 bytes; an error beats a broken code
    with pytest.raises(ir.GiroCodeError, match="bytes"):
        lines(account_holder="Ä" * 70, remittance="Ö" * 140, bic="BEVODEBB")


def test_umlauts_stay_utf8():
    assert lines(account_holder="Müller & Söhne")[5] == "Müller & Söhne"


# ---- XML -> header data

def load(tmp_path, replace=()):
    s = (FIXTURES / "test.xml").read_text(encoding="utf-8")
    for old, new in replace:
        assert old in s, old
        s = s.replace(old, new)
    p = tmp_path / "r.xml"
    p.write_text(s, encoding="utf-8")
    return ir.read_invoice(p)[0]


def test_from_xml_without_paymentreference(tmp_path):
    h = load(tmp_path)
    assert h["iban"] == "DE02120300000000202051"
    assert h["remittance"] is None
    assert h["account_holder"] == "Muster Handwerk GmbH"   # falls back to seller
    assert h["bic"] is None
    z = lines(h)
    assert z[7] == "EUR1249.50" and z[10] == "RE-2026-0042"


def test_payer_direct_debit_account_is_not_used(tmp_path):
    xml = (FIXTURES / "test.xml").read_text(encoding="utf-8")
    if "PayeePartyCreditorFinancialAccount" not in xml:
        pytest.skip("fixture has no payee account element")
    h = load(tmp_path, [("PayeePartyCreditorFinancialAccount", "PayerPartyDebtorFinancialAccount")])
    assert h["iban"] is None


# ---- CLI and PNG

def run(*args):
    return subprocess.run([sys.executable, "-I", "-W", "error", str(SCRIPT), *args],
                          capture_output=True, text=True)


def test_cli_girocode():
    r = run(str(FIXTURES / "test_remittance_differs.xml"), "--girocode")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[10] == "Rechnung RE-2026-0042 Fenster"


def test_cli_error_without_iban():
    r = run(str(FIXTURES / "ubl.xml"), "--girocode")
    assert r.returncode == 1


def test_cli_csv_and_girocode_are_exclusive():
    r = run(str(FIXTURES / "test.xml"), "--csv", "--girocode")
    assert r.returncode == 2


def test_plain_output():
    r = run(str(FIXTURES / "test.xml"))
    assert r.returncode == 0, r.stderr
    assert "2 line items" in r.stdout and "RE-2026-0042" in r.stdout


def test_csv_output():
    r = run(str(FIXTURES / "test.xml"), "--csv")
    assert r.returncode == 0, r.stderr
    rows = r.stdout.strip().splitlines()
    assert rows[0] == "pos,description,quantity,unit,unit_price,vat_percent,total"
    assert len(rows) == 3


def test_png_roundtrip(tmp_path):
    cv2 = pytest.importorskip("cv2")
    pytest.importorskip("segno")
    png = tmp_path / "qr.png"
    r = run(str(FIXTURES / "test_remittance_differs.xml"), "--girocode-png", str(png))
    assert r.returncode == 0, r.stderr
    img = cv2.imread(str(png))
    assert img is not None
    decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    expected = ir.girocode_payload(ir.read_invoice(FIXTURES / "test_remittance_differs.xml")[0])
    assert decoded == expected


# ---- PDF with embedded XML

def make_pdf(tmp_path, attachments):
    pypdf = pytest.importorskip("pypdf")
    w = pypdf.PdfWriter()
    w.add_blank_page(width=595, height=842)
    for name, data in attachments.items():
        w.add_attachment(name, data)
    p = tmp_path / "invoice.pdf"
    with open(p, "wb") as f:
        w.write(f)
    return p


XML_BYTES = (FIXTURES / "test_remittance_differs.xml").read_bytes()


@pytest.mark.parametrize("name", ["factur-x.xml", "ZUGFeRD-invoice.xml", "xrechnung.xml", "other.xml"])
def test_pdf_embedded_xml_is_read(tmp_path, name):
    pdf = make_pdf(tmp_path, {"logo.png": b"\x89PNG", name: XML_BYTES})
    assert ir.read_invoice(pdf) == ir.read_invoice(FIXTURES / "test_remittance_differs.xml")


def test_pdf_known_name_wins_over_other_xml(tmp_path):
    other = (FIXTURES / "test.xml").read_bytes()
    pdf = make_pdf(tmp_path, {"a.xml": other, "factur-x.xml": XML_BYTES})
    assert ir.read_invoice(pdf)[0]["remittance"] == "Rechnung RE-2026-0042 Fenster"


def test_pdf_without_attachments(tmp_path):
    with pytest.raises(SystemExit, match="no embedded files"):
        ir.read_invoice(make_pdf(tmp_path, {}))


def test_pdf_with_ambiguous_xml(tmp_path):
    with pytest.raises(SystemExit, match="no unique invoice XML"):
        ir.read_invoice(make_pdf(tmp_path, {"a.xml": XML_BYTES, "b.xml": XML_BYTES}))


def test_cli_pdf_girocode_and_save_xml(tmp_path):
    pdf = make_pdf(tmp_path, {"factur-x.xml": XML_BYTES})
    saved = tmp_path / "out.xml"
    r = run(str(pdf), "--girocode", "--save-xml", str(saved))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[10] == "Rechnung RE-2026-0042 Fenster"
    assert saved.read_bytes() == XML_BYTES


def test_xml_entities_are_not_expanded(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOPSECRET")
    s = XML_BYTES.decode().replace(
        "<rsm:CrossIndustryInvoice",
        f'<!DOCTYPE x [<!ENTITY e SYSTEM "file://{secret}">]>\n<rsm:CrossIndustryInvoice', 1)
    s = s.replace("Muster Handwerk GmbH", "&e;", 1)
    p = tmp_path / "evil.xml"
    p.write_text(s)
    assert "TOPSECRET" not in str(ir.read_invoice(p))


# ---- checked-in sample PDF (regenerate with tests/fixtures/make_invoice_pdf.py)

SAMPLE_PDF = FIXTURES / "invoice.pdf"


def test_sample_pdf_embeds_the_fixture_xml():
    pytest.importorskip("pypdf")
    assert ir.load_xml(SAMPLE_PDF) == XML_BYTES


def test_cli_sample_pdf():
    pytest.importorskip("pypdf")
    r = run(str(SAMPLE_PDF))
    assert r.returncode == 0, r.stderr
    assert "RE-2026-0042" in r.stdout and "2 line items" in r.stdout


def test_cli_sample_pdf_girocode():
    pytest.importorskip("pypdf")
    r = run(str(SAMPLE_PDF), "--girocode")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[5:8] == ["Muster Handwerk GmbH", "DE02120300000000202051",
                                         "EUR1249.50"]
    assert r.stdout.split("\n")[10] == "Rechnung RE-2026-0042 Fenster"


# ---- JSON output (consumed by cmd/webshare)

def test_cli_json_with_girocode():
    pytest.importorskip("pypdf")
    import json
    r = run(str(SAMPLE_PDF), "--json")
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["header"]["number"] == "RE-2026-0042"
    assert d["header"]["amount_due"] == "1249.50"
    assert len(d["items"]) == 2 and d["items"][0]["description"] == "Fenster einbauen"
    assert d["girocode"].split("\n")[10] == "Rechnung RE-2026-0042 Fenster"
    assert d["girocode_error"] is None and d["warnings"] == []


def test_json_collects_warnings():
    d = ir.as_json(header(remittance=None), [])
    assert d["girocode"].split("\n")[10] == "RE-1"
    assert d["warnings"] and "PaymentReference" in d["warnings"][0]


def test_json_reports_girocode_error_instead_of_failing():
    d = ir.as_json(header(currency="CHF"), [])
    assert d["girocode"] is None and "EUR" in d["girocode_error"]


def test_cli_json_and_csv_are_exclusive():
    assert run(str(FIXTURES / "test.xml"), "--csv", "--json").returncode == 2


# ---- broken input gives a one-line message, not a traceback

@pytest.mark.parametrize("content", [b"\x89PNG not an invoice", b"%PDF-1.7 broken"])
def test_cli_broken_input_clean_message(tmp_path, content):
    pytest.importorskip("pypdf")
    p = tmp_path / "x"
    p.write_bytes(content)
    r = run(str(p), "--json")
    assert r.returncode == 1
    assert "Traceback" not in r.stderr and len(r.stderr.strip().splitlines()) == 1
