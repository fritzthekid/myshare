"""Tests for the invoice generator (GitHub issue #12).

Every requirement ID R1-R23 (and D6) appears in at least one test name.
Invoices are synthetic; variants are derived from examples/ in tmp_path.
"""
import copy
import datetime as dt
import os
import re
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
pytest.importorskip("weasyprint")
pytest.importorskip("drafthorse")
pypdf = pytest.importorskip("pypdf")

import invoice_reader as ir  # noqa: E402
from invoicegen import calc, cli, fmt, schema  # noqa: E402
from invoicegen.units import UNIT_CODES  # noqa: E402

HERE = Path(__file__).parent
ROOT = HERE.parent
EXAMPLES = ROOT / "examples"
TEMPLATE = ROOT / "template"
FIXTURES = HERE / "fixtures" / "generator"

BASE_INVOICE = yaml.safe_load((EXAMPLES / "invoice-2026-007.yaml").read_text(encoding="utf-8"))
BASE_SENDER = yaml.safe_load((EXAMPLES / "sender.yaml").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- helpers

def write_case(tmp_path, invoice=None, sender=None, drop=(), drop_sender=()):
    """Write invoice + sender YAML (base examples with changes) and return both paths."""
    inv = copy.deepcopy(BASE_INVOICE)
    inv.update(invoice or {})
    for key in drop:
        inv.pop(key, None)
    snd = copy.deepcopy(BASE_SENDER)
    snd.update(sender or {})
    for key in drop_sender:
        snd.pop(key, None)
    shutil.copy(EXAMPLES / "logo.svg", tmp_path / "logo.svg")
    inv_path = tmp_path / f"invoice-{inv.get('number', 'x')}.yaml"
    snd_path = tmp_path / "sender.yaml"
    inv_path.write_text(yaml.safe_dump(inv, allow_unicode=True, sort_keys=False), encoding="utf-8")
    snd_path.write_text(yaml.safe_dump(snd, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return inv_path, snd_path


def errors_for(tmp_path, **kw):
    inv_path, snd_path = write_case(tmp_path, **kw)
    with pytest.raises(schema.InvoiceError) as e:
        schema.load(inv_path, snd_path)
    return e.value.errors


def build(tmp_path, *extra, template=TEMPLATE, **kw):
    """Build via the CLI in-process; returns (exit code, pdf path)."""
    inv_path, snd_path = write_case(tmp_path, **kw)
    out = tmp_path / "out"
    code = cli.main(["build", str(inv_path), "--sender", str(snd_path),
                     "--template", str(template), "-o", str(out), *extra])
    number = yaml.safe_load(inv_path.read_text(encoding="utf-8")).get("number", "")
    return code, out / f"{cli.output_stem(str(number))}.pdf"


def pages_text(pdf):
    return [p.extract_text() for p in pypdf.PdfReader(pdf).pages]


def embedded_xml(pdf):
    return ir.load_xml(pdf)


def item(text="Leistung", quantity=1, unit="piece", unit_price="100.00", vat=19, **kw):
    return {"text": text, "quantity": quantity, "unit": unit, "unit_price": unit_price,
            "vat": vat, **kw}


def items_of(*specs):
    return [item(**s) for s in specs]


def compute(*specs):
    """Totals for items given as dicts, going through the real validator."""
    c = schema._Checker("test")
    parsed = []
    for n, s in enumerate(specs, 1):
        d = item(**s)
        parsed.append(schema.Item(n, d["text"], c.quantity(d["quantity"], "q"), d["unit"],
                                  UNIT_CODES[d["unit"]], c.money(d["unit_price"], "p"),
                                  c.rate(d["vat"], "v"), d.get("vat_category", "S")))
    assert not c.errors, c.errors
    return calc.compute(parsed)


@pytest.fixture(scope="module")
def example_pdf(tmp_path_factory):
    """The example invoice from the issue, built once with GiroCode and XML."""
    tmp = tmp_path_factory.mktemp("example")
    code, pdf = build(tmp, "--girocode", "--keep-xml")
    assert code == 0
    return pdf


# --------------------------------------------------------------------------- input handling

def test_R1_unknown_missing_and_wrong_type_name_file_path_and_reason(tmp_path):
    errs = errors_for(tmp_path, invoice={"colour": "blue", "date": "tomorrow",
                                          "recipient": {"name": "X", "street": "S",
                                                        "postcode": "1", "country": "DE"}})
    text = "\n".join(errs)
    assert all(str(tmp_path / "invoice-2026-007.yaml") in e for e in errs)
    assert "colour: unknown key" in text
    assert "date: expected a date" in text
    assert "recipient.city: missing mandatory key" in text


def test_R1_invalid_input_writes_no_pdf(tmp_path, capsys):
    code, pdf = build(tmp_path, invoice={"bogus": 1})
    assert code != 0 and not pdf.exists()
    assert "bogus: unknown key" in capsys.readouterr().err


def test_R1_duplicate_yaml_key_is_rejected(tmp_path):
    inv_path, snd_path = write_case(tmp_path)
    inv_path.write_text(inv_path.read_text(encoding="utf-8") + 'number: "2026-008"\n',
                        encoding="utf-8")
    with pytest.raises(schema.InvoiceError, match="duplicate key 'number'"):
        schema.load(inv_path, snd_path)


def test_R2_money_float_rejected_with_quote_hint(tmp_path):
    errs = errors_for(tmp_path, invoice={"items": [item(unit_price=350.5)]})
    assert any("items[1].unit_price" in e and "quote it" in e and '"350.50"' in e for e in errs)


def test_R2_money_int_and_quantity_float_accepted(tmp_path):
    inv_path, snd_path = write_case(tmp_path, invoice={"items": [item(quantity=12.5, unit_price=58)]})
    inv, _ = schema.load(inv_path, snd_path)
    assert inv.items[0].quantity == Decimal("12.5") and inv.items[0].unit_price == Decimal(58)
    assert isinstance(inv.items[0].quantity, Decimal)


def test_R3_totals_in_yaml_are_rejected(tmp_path):
    errs = errors_for(tmp_path, invoice={"gross": "2112.25",
                                          "items": [item(total="100.00")]})
    text = "\n".join(errs)
    assert "gross: computed totals are not allowed" in text
    assert "items[1].total: computed totals are not allowed" in text


def test_R4_all_missing_mandatory_content_reported_at_once(tmp_path):
    errs = errors_for(tmp_path, drop=("service_date",), drop_sender=("tax_number", "vat_id"),
                      invoice={"recipient": {"name": "Erika Beispiel", "postcode": "71634",
                                             "city": "Ludwigsburg", "country": "DE"},
                               "items": [item(vat=0, vat_category="E")]})
    text = "\n".join(errs)
    for expected in ("tax number (Steuernummer) or VAT id", "recipient.street: missing",
                     "service date or service period", "VAT exemption note"):
        assert expected in text, expected
    assert len(errs) >= 4


def test_R4_cli_prints_all_problems_in_one_message(tmp_path, capsys):
    code, _ = build(tmp_path, drop=("service_date", "due_date"), drop_sender=("iban",))
    err = capsys.readouterr().err
    assert code == 1
    assert "service date" in err and "due_date" in err and "iban" in err


@pytest.mark.parametrize("changes, expected", [
    ({"due_date": dt.date(2026, 11, 30)}, "due date 2026-11-30 is before"),
    ({"date": "01.12.2026"}, "expected a date in ISO 8601"),
    ({"date": dt.datetime(2026, 12, 1, 10, 0)}, "date with time"),
])
def test_R5_dates(tmp_path, changes, expected):
    assert any(expected in e for e in errors_for(tmp_path, invoice=changes))


def test_R5_service_period_order(tmp_path):
    errs = errors_for(tmp_path, drop=("service_date",),
                      invoice={"service_period": {"from": dt.date(2026, 11, 20),
                                                  "to": dt.date(2026, 11, 1)}})
    assert any("service_period" in e and "is after" in e for e in errs)


def test_R6_iban_check_digits(tmp_path):
    errs = errors_for(tmp_path, sender={"iban": "DE02 1203 0000 0000 2020 52"})
    assert any("mod-97" in e for e in errs)


def test_R6_girocode_requires_eur(tmp_path, capsys):
    code, pdf = build(tmp_path, "--girocode", invoice={"currency": "CHF"})
    assert code == 1 and not pdf.exists()
    assert "EUR" in capsys.readouterr().err


def test_D6_units_mapped_and_unknown_rejected(tmp_path):
    assert UNIT_CODES == {"piece": "C62", "hour": "HUR", "day": "DAY", "kg": "KGM",
                          "m": "MTR", "m2": "MTK", "lump_sum": "LS"}
    errs = errors_for(tmp_path, invoice={"items": [item(unit="Stück")]})
    assert any("unknown unit 'Stück'" in e for e in errs)


def test_yaml_norway_problem_gives_a_hint(tmp_path):
    errs = errors_for(tmp_path, invoice={"recipient": {**BASE_INVOICE["recipient"], "country": False}})
    assert any("recipient.country" in e and "quote" in e for e in errs)


# --------------------------------------------------------------------------- calculation

def test_R7_decimal_only_and_half_up():
    t = compute({"quantity": 1, "unit_price": "0.125", "vat": 19})
    assert t.lines[0].net == Decimal("0.13")              # half up, not banker's 0.12
    for value in (t.net, t.vat, t.gross, t.due, *(g.tax for g in t.groups)):
        assert isinstance(value, Decimal) and value.as_tuple().exponent == -2


def test_R8_line_net_rounded_and_document_net_is_sum_of_rounded_lines():
    t = compute({"quantity": 3, "unit_price": "0.335"}, {"quantity": 3, "unit_price": "0.335"})
    assert [line.net for line in t.lines] == [Decimal("1.01"), Decimal("1.01")]
    assert t.net == Decimal("2.02")                       # not round(2.01)


def test_R9_R10_one_rate():
    t = compute({"quantity": 3, "unit_price": "350.00"}, {"quantity": "12.5", "unit": "hour",
                                                          "unit_price": "58.00"})
    assert (t.net, t.vat, t.gross, t.due) == (Decimal("1775.00"), Decimal("337.25"),
                                              Decimal("2112.25"), Decimal("2112.25"))


def test_R9_R10_two_rates_19_and_7():
    t = compute({"unit_price": "100.00", "vat": 19}, {"unit_price": "50.00", "vat": 7},
                {"unit_price": "10.00", "vat": 19})
    assert [(g.rate, g.basis, g.tax) for g in t.groups] == [
        (Decimal(19), Decimal("110.00"), Decimal("20.90")),
        (Decimal(7), Decimal("50.00"), Decimal("3.50"))]
    assert t.vat == Decimal("24.40") and t.gross == Decimal("184.40")


def test_R9_R10_rounding_per_rate_not_per_line():
    specs = [{"unit_price": "0.13"}] * 3
    t = compute(*specs)
    per_line = sum(calc.round2(Decimal("0.13") * 19 / 100) for _ in specs)
    assert per_line == Decimal("0.06")                    # what per-line rounding would give
    assert t.vat == Decimal("0.07")                       # 0.39 * 19 % = 0.0741 -> 0.07


def test_R10_quantity_with_three_decimals():
    t = compute({"quantity": "2.333", "unit": "hour", "unit_price": "12.34"})
    assert t.lines[0].net == Decimal("28.79")             # 28.78922


def test_R10_zero_vat_document():
    t = compute({"unit_price": "500.00", "vat": 0, "vat_category": "E"})
    assert (t.vat, t.gross) == (Decimal("0.00"), Decimal("500.00"))
    assert [(g.category, g.tax) for g in t.groups] == [("E", Decimal("0.00"))]


# --------------------------------------------------------------------------- VAT categories

SMALL_BUSINESS = {"items": [item(vat=0, vat_category="E")],
                  "vat_exemption_reason": "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet."}
REVERSE_CHARGE = {"items": [item(vat=0, vat_category="AE")],
                  "vat_exemption_reason": "Steuerschuldnerschaft des Leistungsempfängers "
                                          "(Reverse Charge).",
                  "recipient": {**BASE_INVOICE["recipient"], "name": "Kunde SARL",
                                "country": "FR", "vat_id": "FR12345678901"}}


@pytest.mark.parametrize("changes, expected", [
    ({"items": [item(vat=0, vat_category="E")]}, "VAT exemption note"),
    ({"items": [item(vat=19, vat_category="E")],
      "vat_exemption_reason": "x"}, "category E requires vat: 0"),
    ({"items": [item(vat=0)]}, "standard rate (S) needs a rate > 0"),
    ({"items": [item(vat=0, vat_category="Z")]}, "unsupported VAT category 'Z'"),
    ({**REVERSE_CHARGE, "recipient": BASE_INVOICE["recipient"]}, "requires the recipient's VAT id"),
    ({"vat_exemption_reason": "x"}, "only allowed with vat_category E or AE"),
    ({"items": [item(vat=0, vat_category="E"), item(vat=0, vat_category="AE")],
      "vat_exemption_reason": "x"}, "mixing exempt (E) and reverse charge (AE)"),
])
def test_R11_category_rules(tmp_path, changes, expected):
    assert any(expected in e for e in errors_for(tmp_path, invoice=changes))


@pytest.mark.parametrize("case", [SMALL_BUSINESS, REVERSE_CHARGE], ids=["E", "AE"])
def test_R11_exemption_reason_in_pdf_and_xml(tmp_path, case):
    code, pdf = build(tmp_path, invoice=case)
    assert code == 0
    reason = case["vat_exemption_reason"]
    assert reason in " ".join(" ".join(pages_text(pdf)).split())
    xml = embedded_xml(pdf).decode()
    assert f"<ram:ExemptionReason>{reason}</ram:ExemptionReason>" in xml
    assert f"<ram:CategoryCode>{case['items'][0]['vat_category']}</ram:CategoryCode>" in xml


# --------------------------------------------------------------------------- PDF

def test_R12_all_blocks_present(example_pdf):
    text = pages_text(example_pdf)[0]
    for block in ("Muster Handwerk GmbH",                       # header
                  "Erika Beispiel", "Musterweg 1", "71634 Ludwigsburg",   # address window
                  "Rechnungsnummer", "Rechnungsdatum", "Leistungsdatum", "Fällig am",
                  "Fensterbau, Material", "Montage",          # item table
                  "USt 19 % auf",                             # VAT summary
                  "Nettobetrag", "Gesamtbetrag", "Zahlbetrag",   # totals
                  "Bitte überweisen", "Verwendungszweck",     # payment block
                  "Geschäftsführer: Max Muster"):             # footer
        assert block in text, block


def test_R12_template_and_sender_changes_need_no_code(tmp_path):
    template = tmp_path / "template"
    shutil.copytree(TEMPLATE, template)
    html = template / "invoice.html"
    html.write_text(html.read_text(encoding="utf-8").replace(
        "<h1>Rechnung", "<p>TEMPLATE-MARKER-42</p><h1>Rechnung"), encoding="utf-8")
    code, pdf = build(tmp_path, template=template, sender={"name": "Andere Firma KG"})
    assert code == 0
    text = pages_text(pdf)[0]
    assert "TEMPLATE-MARKER-42" in text and "Andere Firma KG" in text


def test_R12_address_window_at_din_5008_form_b_position(example_pdf):
    """Recipient lines lie in the address zone: 62.7-90 mm from top, from 20 mm from left."""
    page = pypdf.PdfReader(example_pdf).pages[0]
    height = float(page.mediabox.height)
    found = {}

    def visit(text, cm, tm, font_dict, font_size):
        if text.strip() in ("Erika Beispiel", "71634 Ludwigsburg"):
            x, y = tm[4] * cm[0] + cm[4], tm[5] * cm[3] + cm[5]
            found[text.strip()] = (x / 72 * 25.4, (height - y) / 72 * 25.4)

    page.extract_text(visitor_text=visit)
    assert set(found) == {"Erika Beispiel", "71634 Ludwigsburg"}, found
    for x_mm, y_mm in found.values():
        assert 20 <= x_mm <= 30, x_mm
        assert 62.7 <= y_mm <= 90, y_mm


def test_R13_german_on_pdf_iso_in_xml_same_values(example_pdf):
    text = pages_text(example_pdf)[0]
    header, items = ir.read_invoice(example_pdf)
    assert fmt.money(Decimal(header["amount_due"])) == "2.112,25 €" and "2.112,25 €" in text
    assert header["amount_due"] == "2112.25"
    assert header["date"] == "20261201" and fmt.date(dt.date(2026, 12, 1)) in text
    assert header["due_date"] == "20261215" and "15.12.2026" in text
    assert items[1]["quantity"] == "12.5" and "12,5" in text


def test_R14_long_tables_flow_with_footer_and_page_numbers(tmp_path):
    many = [item(text=f"Position Nummer {n}", unit_price="10.00") for n in range(1, 81)]
    code, pdf = build(tmp_path, invoice={"items": many})
    assert code == 0
    pages = pages_text(pdf)
    n = len(pages)
    assert n >= 2
    for i, text in enumerate(pages, 1):
        assert f"Seite {i} von {n}" in text
        assert "Geschäftsführer: Max Muster" in text           # footer on every page
        assert ("Rechnungsnummer" in text) == (i == 1)          # header block only on page 1
    assert "Position Nummer 80" in pages[-1] or "Position Nummer 80" in "".join(pages)


def _fonts(pdf):
    reader = pypdf.PdfReader(pdf)
    for page in reader.pages:
        for font in page["/Resources"]["/Font"].values():
            font = font.get_object()
            for desc in [font.get("/FontDescriptor")] + [
                    d.get_object().get("/FontDescriptor") for d in font.get("/DescendantFonts", [])]:
                if desc is not None:
                    yield font["/BaseFont"], desc.get_object()


def test_R15_all_fonts_embedded_and_pdfa3_declared(example_pdf):
    fonts = list(_fonts(example_pdf))
    assert fonts
    for name, desc in fonts:
        assert any(k in desc for k in ("/FontFile", "/FontFile2", "/FontFile3")), name
    reader = pypdf.PdfReader(example_pdf)
    xmp = reader.trailer["/Root"]["/Metadata"].get_object().get_data()
    assert b"<pdfaid:part>3</pdfaid:part>" in xmp
    assert len(reader.trailer["/ID"]) == 2                      # ISO 19005-3, 6.1.3
    for page in reader.pages:                                   # ISO 19005-3, 6.2.8
        for img in page["/Resources"].get("/XObject", {}).values():
            assert img.get_object().get("/Interpolate", False) != True  # noqa: E712


def test_R15_verapdf_validation(example_pdf):
    verapdf = shutil.which("verapdf") or os.environ.get("VERAPDF")
    if not verapdf:
        if os.environ.get("MUSTANG_CLI") and shutil.which("java"):
            pytest.skip("standalone veraPDF not installed - PDF/A-3 is checked by "
                        "test_R19 instead (Mustang runs veraPDF internally)")
        pytest.skip("veraPDF not installed (put verapdf on PATH or set VERAPDF) - "
                    "PDF/A-3 conformance NOT checked")
    r = subprocess.run([verapdf, "--format", "text", str(example_pdf)],
                       capture_output=True, text=True, timeout=300)
    assert r.stdout.startswith("PASS"), r.stdout + r.stderr


# --------------------------------------------------------------------------- XML and embedding

def test_R16_embedded_file_properties(example_pdf):
    root = pypdf.PdfReader(example_pdf).trailer["/Root"]
    names = root["/Names"]["/EmbeddedFiles"]["/Names"]
    assert names[0] == "factur-x.xml"
    spec = names[1].get_object()
    assert spec["/AFRelationship"] == "/Alternative"
    assert spec["/F"] == spec["/UF"] == "factur-x.xml"
    assert spec["/EF"]["/F"].get_object()["/Subtype"] == "/text/xml"
    assert [a.get_object()["/F"] for a in root["/AF"]] == ["factur-x.xml"]
    xmp = root["/Metadata"].get_object().get_data()
    assert b"<fx:ConformanceLevel>EN 16931</fx:ConformanceLevel>" in xmp
    assert b"urn:cen.eu:en16931:2017" in embedded_xml(example_pdf)
    if shutil.which("pdfdetach"):
        out = subprocess.run(["pdfdetach", "-list", str(example_pdf)], capture_output=True,
                             text=True).stdout
        assert "factur-x.xml" in out


def test_R17_girocode_matches_xml(example_pdf):
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    images = pypdf.PdfReader(example_pdf).pages[0].images
    decoded = []
    for img in images:
        arr = cv2.imdecode(np.frombuffer(img.data, np.uint8), cv2.IMREAD_GRAYSCALE)
        if arr is not None:
            text, _, _ = cv2.QRCodeDetector().detectAndDecode(arr)
            if text:
                decoded.append(text)
    assert len(decoded) == 1, f"expected one GiroCode, found {len(decoded)}"
    lines = decoded[0].split("\n")
    header, _ = ir.read_invoice(example_pdf)
    assert lines[6] == header["iban"]
    assert lines[7] == f"EUR{header['amount_due']}"
    assert lines[10] == header["remittance"]


def test_R17_no_girocode_without_flag(tmp_path):
    code, pdf = build(tmp_path)
    assert code == 0 and "GiroCode" not in pages_text(pdf)[0]


ROUND_TRIP_CASES = {
    "example": {},
    "two_rates": {"items": items_of({"text": "Buch", "unit_price": "20.00", "vat": 7},
                                    {"text": "Beratung", "quantity": "1.5", "unit": "hour",
                                     "unit_price": "80.00", "vat": 19})},
    "small_business": SMALL_BUSINESS,
    "reverse_charge": REVERSE_CHARGE,
    "service_period": {"service_period": {"from": dt.date(2026, 11, 1), "to": dt.date(2026, 11, 20)}},
}


@pytest.mark.parametrize("case", ROUND_TRIP_CASES, ids=list(ROUND_TRIP_CASES))
def test_R18_round_trip_with_invoice_reader(tmp_path, case):
    changes = dict(ROUND_TRIP_CASES[case])
    drop = ("service_date",) if "service_period" in changes else ()
    code, pdf = build(tmp_path, invoice=changes, drop=drop)
    assert code == 0
    inv, snd = schema.load(tmp_path / "invoice-2026-007.yaml", tmp_path / "sender.yaml")
    totals = calc.compute(inv.items)
    header, items = ir.read_invoice(pdf)

    assert header["number"] == inv.number
    assert header["date"] == inv.date.strftime("%Y%m%d")
    assert header["seller"] == snd.name and header["buyer"] == inv.recipient.name
    assert header["iban"] == snd.iban
    assert header["remittance"] == inv.payment_reference
    for key, value in (("net", totals.net), ("tax", totals.vat), ("gross", totals.gross),
                       ("amount_due", totals.due)):
        assert Decimal(header[key]) == value, key
    assert len(items) == len(inv.items)
    for got, line in zip(items, totals.lines):
        it = line.item
        assert got["pos"] == str(it.pos)
        assert got["description"] == it.text
        assert Decimal(got["quantity"]) == it.quantity
        assert got["unit"] == it.unit_code
        assert Decimal(got["unit_price"]) == it.unit_price
        assert Decimal(got["vat_percent"]) == it.vat_rate
        assert Decimal(got["total"]) == line.net


def test_R19_xml_valid_against_factur_x_en16931_xsd(example_pdf):
    from lxml import etree
    import drafthorse
    xsd = Path(drafthorse.__file__).parent / "schema" / "Factur-X_1.0.07_EN16931.xsd"
    schema_ = etree.XMLSchema(etree.parse(str(xsd)))
    doc = etree.fromstring(embedded_xml(example_pdf))
    assert schema_.validate(doc), schema_.error_log


def test_R19_mustang_or_kosit_validation(example_pdf):
    mustang = os.environ.get("MUSTANG_CLI")            # path to Mustang-CLI-*.jar
    if not mustang or not shutil.which("java"):
        pytest.skip("Mustang CLI not available (set MUSTANG_CLI to the jar and install java) - "
                    "EN 16931 schematron rules NOT checked; KoSIT validator not wired up")
    r = subprocess.run(["java", "-jar", mustang, "--no-notices", "--action", "validate",
                        "--source", str(example_pdf)], capture_output=True, text=True, timeout=600)
    # Both parts must pass: <pdf> (PDF/A-3 via veraPDF) and <xml> (EN 16931 schematron).
    # The overall <summary> alone is not enough - it can say valid with an invalid <pdf>.
    for part in ("pdf", "xml"):
        m = re.search(rf"<{part}>.*?<summary status=\"(\w+)\"/>", r.stdout, re.S)
        assert m and m.group(1) == "valid", f"{part}: " + r.stdout[-3000:]


def _money_after(label, text):
    m = re.search(rf"{label}\s+([\d.]+,\d{{2}}) €", text)
    assert m, f"{label} not found in PDF text"
    return fmt.parse_money(m.group(1))


@pytest.mark.parametrize("case", ["example", "two_rates", "small_business"])
def test_R20_pdf_totals_equal_xml(tmp_path, case):
    code, pdf = build(tmp_path, invoice=ROUND_TRIP_CASES[case])
    assert code == 0
    text = "\n".join(pages_text(pdf))
    header, _ = ir.read_invoice(pdf)
    assert _money_after("Nettobetrag", text) == Decimal(header["net"])
    assert _money_after("Umsatzsteuer gesamt", text) == Decimal(header["tax"])
    assert _money_after("Gesamtbetrag", text) == Decimal(header["gross"])
    assert _money_after("Zahlbetrag", text) == Decimal(header["amount_due"])


# --------------------------------------------------------------------------- CLI

def _run_cli(invoice_path, sender_path, out):
    return subprocess.run(
        [sys.executable, "-I", str(ROOT / "invoice"), "build", str(invoice_path),
         "--sender", str(sender_path), "--template", str(TEMPLATE), "-o", str(out)],
        capture_output=True, text=True)


def test_R21_cli_exit_codes_and_no_output_on_error(tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()

    r = _run_cli(*write_case(good), good / "out")
    assert r.returncode == 0, r.stderr
    assert (good / "out" / "invoice-2026-007.pdf").is_file()

    r = _run_cli(*write_case(bad, invoice={"items": [item(unit_price=1.5)]}), bad / "out")
    assert r.returncode != 0
    assert "unit_price" in r.stderr
    assert not (bad / "out").exists() or not list((bad / "out").iterdir())


def test_R22_reproducible_xml_and_text(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _, pdf_a = build(a, "--keep-xml")
    _, pdf_b = build(b, "--keep-xml")
    assert pdf_a.with_suffix(".xml").read_bytes() == pdf_b.with_suffix(".xml").read_bytes()
    assert embedded_xml(pdf_a) == embedded_xml(pdf_b)
    assert pages_text(pdf_a) == pages_text(pdf_b)


def test_R23_no_overwrite_without_force(tmp_path, capsys):
    code, pdf = build(tmp_path)
    assert code == 0 and pdf.name == "invoice-2026-007.pdf"
    before = pdf.read_bytes()
    code, _ = build(tmp_path, invoice={"note": "geändert"})
    assert code == 1 and "--force" in capsys.readouterr().err
    assert pdf.read_bytes() == before
    code, _ = build(tmp_path, "--force", invoice={"note": "geändert"})
    assert code == 0 and pdf.read_bytes() != before


def test_R23_name_override_and_safe_stem(tmp_path):
    assert cli.output_stem("2026/007 A") == "invoice-2026_007_A"
    code, _ = build(tmp_path, "--name", "custom")
    assert code == 0 and (tmp_path / "out" / "custom.pdf").is_file()


def test_examples_build_cleanly(example_pdf):
    """The shipped examples stay valid (they double as documentation)."""
    assert example_pdf.is_file() and example_pdf.with_suffix(".xml").is_file()
