# Invoice generator: YAML → hybrid e-invoice PDF (ZUGFeRD / Factur-X)

Status: implemented in `tools/invoice/invoicegen` (GitHub issue #12). Every requirement has an ID; every ID needs at least one test (tests reference the ID in their name or docstring).

## Goal

Generate a printable, human-readable invoice PDF with an embedded machine-readable Factur-X XML from two small, hand-editable YAML files:

- a fixed sender file (rarely changes) plus a fixed layout template ("Rohling"),
- one YAML file per invoice (recipient, dates, line items).

The YAML is the single source of truth. The XML is derived output and is never edited or supplied as input. The existing `rechnung_lesen.py` (now `invoice_reader.py`) is reused as an independent reader for round-trip checks.

## Inputs and outputs

```
sender.yaml          # name, address, tax id (Steuernummer and/or USt-IdNr.), IBAN, BIC, contact, footer text, logo path
template/            # invoice.html + invoice.css + assets (logo); layout only, no business data
invoice-<no>.yaml    # per invoice, see schema below
        ↓
invoice-<no>.pdf     # PDF/A-3 with embedded factur-x.xml (profile EN 16931)
invoice-<no>.xml     # optional: the same XML as a separate file (--keep-xml)
```

Example `invoice-<no>.yaml`:

```yaml
number: "2026-007"
date: 2026-12-01
service_date: 2026-11-20          # or: service_period: {from: 2026-11-01, to: 2026-11-20}
due_date: 2026-12-15
payment_reference: "Rechnung 2026-007"   # optional; default: number
currency: EUR                      # optional; default EUR
recipient:
  name: Erika Beispiel
  street: Musterweg 1
  postcode: "71634"
  city: Ludwigsburg
  country: DE
items:
  - text: Fensterbau, Material
    quantity: 3
    unit: piece                    # mapped to UN/ECE codes (piece→C62, hour→HUR, ...)
    unit_price: "350.00"
    vat: 19
  - text: Montage
    quantity: "12.5"
    unit: hour
    unit_price: "58.00"
    vat: 19
note: "Zahlbar ohne Abzug."
```

## Acceptance criteria

### Input handling

- **R1** Invoice YAML is validated against a schema before anything is rendered. Unknown keys, missing mandatory keys and wrong types fail with an error that names the file, the key path and the reason; no PDF is written.
- **R2** Monetary values (`unit_price`) must be strings or integers; a YAML float for a money value is rejected with a hint to quote it. Quantities may be integers, floats or strings and are parsed as `Decimal`.
- **R3** The YAML must not contain computed totals (net, VAT, gross). If such keys are present the file is rejected, so totals cannot contradict the items.
- **R4** Mandatory content per § 14 UStG is checked before rendering: sender name and address, recipient name and address, tax number or VAT id of the sender, unique sequential-style invoice number (non-empty), invoice date, service date or period, items with quantity, unit price and VAT rate, and the VAT exemption note where applicable. Each missing item is reported by name in one error message (all at once, not one by one).
- **R5** Dates are real dates (ISO 8601). `due_date` must not be before `date`; `service_period.from` must not be after `to`.
- **R6** Sender IBAN is checked with the ISO 13616 mod-97 check; currency EUR is required if a GiroCode is requested (see R17).

### Calculation

- **R7** All arithmetic uses `Decimal`, never `float`. Rounding mode is ROUND_HALF_UP to 2 decimals.
- **R8** Line net = quantity × unit price, rounded to 2 decimals. Document net = sum of rounded line nets.
- **R9** VAT is calculated per VAT rate (per EN 16931 VAT breakdown), on the sum of the line nets of that rate, and rounded once per rate; it is not rounded per line. Total VAT = sum over rates. Gross = net + VAT. Amount due = gross (prepayments are a non-goal).
- **R10** Test vectors cover: one rate; two rates (19 % and 7 %); a case where per-line rounding and per-rate rounding give different VAT (the test asserts the per-rate result); quantity with three decimals; a zero-VAT document.

### VAT categories

- **R11** Supported categories: standard rate (S), exempt with mandatory reason text (E, used for § 19 UStG small-business invoices, then `vat: 0` and `vat_exemption_reason` are both required), and reverse charge (AE, requires buyer VAT id and the legal note). Any other value is rejected. The exemption reason appears both on the PDF and in the XML.

### PDF

- **R12** The layout comes only from the template. Changing sender data or the template changes no code. Header (sender, logo), address window field (DIN 5008 position for a window envelope), invoice metadata block (number, date, service date, due date), item table, VAT summary, totals, payment block, footer are all present in the rendered PDF text (verified by text extraction).
- **R13** Numbers and dates on the PDF are formatted German style (`1.249,50 €`, `01.12.2026`); the XML uses ISO / plain decimal formats. A test asserts both representations belong to the same values.
- **R14** Long item tables flow onto further pages; the header block is not repeated, the footer and page number ("Seite x von y") are on every page.
- **R15** The output is PDF/A-3 conformant with all fonts embedded. If `verapdf` is installed, the test suite runs it and requires zero failures; if not installed, that test is skipped with an explicit reason (never silently passed).

### XML and embedding

- **R16** The embedded file is named `factur-x.xml`, has relationship `Alternative` (or `Data` if the library demands it, decision recorded below), media type `text/xml`, and the conformance level is `EN 16931`. `pdfdetach -list` shows it.
- **R17** (Optional) With `--girocode` a GiroCode (EPC-QR, same function as in `rechnung_lesen.py`) is placed in the payment block. Its payload must decode (OpenCV in tests) to the same IBAN, amount (amount due) and reference as the XML.
- **R18** Round trip: for every test invoice, `rechnung_lesen.py` applied to the embedded XML returns the same invoice number, date, sender and recipient names, IBAN, payment reference, net, VAT, gross, due amount and the same item list (position, text, quantity, unit, unit price, VAT rate, line total) as the input YAML plus the calculated values.
- **R19** If the Mustang CLI or the KoSIT validator is available, the XML must validate without errors; otherwise that test is skipped with an explicit reason.
- **R20** PDF text and XML never differ: a test extracts the totals from the PDF text and compares them with the XML values.

### CLI and reproducibility

- **R21** `invoice build invoice-2026-007.yaml --sender sender.yaml --template template/ -o out/` writes the PDF; exit code 0 on success, non-zero with no output file on any validation error (R1–R6, R11).
- **R22** Building the same inputs twice gives identical XML and identical visible PDF text. (Byte-identical PDFs are not required; creation timestamps may differ, or are fixed via `--source-date-epoch`.)
- **R23** An existing output file is not overwritten without `--force`. The invoice number is the file name stem by default.

## Decisions

- **D1** One YAML file per invoice, one sender file. YAML (not TOML or JSON) because it is human-readable, supports comments and multi-line text.
- **D2** The XML is derived. Reading an existing XML into YAML is out of scope; `rechnung_lesen.py` stays a separate reader tool.
- **D3** Profile `EN 16931` (not `extended`): widest acceptance in receiving software; the extended fields are not needed.
- **D4** Rendering via HTML + CSS with WeasyPrint (layout editable in a browser). If WeasyPrint cannot produce a PDF/A-3 that passes R15, the fallback is generating a normal PDF and converting with a PDF/A tool, or Typst; record the outcome here.
  *Outcome:* WeasyPrint 70 with `pdf_variant="pdf/a-3b"` plus Jinja2 for the template. All fonts are embedded (checked by a test). Full PDF/A-3 conformance is not yet verified: veraPDF was not available on the development machine, so the R15 veraPDF test skips with a reason until `verapdf` is installed.
- **D5** XML generation and embedding via `drafthorse` (CII model) or the `factur-x` library; pick one and record why. The choice is hidden behind one small module so the other can replace it.
  *Outcome:* `drafthorse`, in `invoicegen/facturx.py`. It does both jobs: it builds the XML from a typed model and validates it against the Factur-X 1.0.07 EN 16931 XSD on serialisation, and it embeds the XML with the Factur-X XMP schema. `factur-x` can only embed, so it would need a second library for the XML.
- **D6** Units: a fixed mapping table from friendly names to UN/ECE Rec. 20 codes (`piece→C62`, `hour→HUR`, `day→DAY`, `kg→KGM`, `m→MTR`, `m2→MTK`, `lump_sum→LS`); unknown units are rejected.
- **D7** Language: code, comments, documentation and error messages in English. Invoice content and PDF labels are German by default; labels live in the template/locale file, so another language is a data change.
- **D8** Invoice numbers are supplied by the user in the YAML. The tool does not manage a counter. (A check for duplicates in the output directory is allowed as a warning.)
- **D9** The XML part is authoritative if PDF and XML ever disagree. This is why R20 exists.

- **D10** Output file name: `invoice-<number>.pdf` in the output directory (default: the invoice file's directory). Characters other than letters, digits, `.`, `_` and `-` in the number become `_`. `--name STEM` overrides the name (R23).
- **D11** `due_date` is mandatory. EN 16931 BR-CO-25 requires a due date or payment terms when an amount is due, and the payment block needs a date.
- **D12** `--source-date-epoch` is not implemented. drafthorse stamps the PDF metadata with the current time when embedding. R22 only requires identical XML and identical visible text, and both are tested.
- **D13** VAT exemption: one `vat_exemption_reason` per invoice, so mixing E and AE items in one invoice is rejected. For AE the XML also carries the code `VATEX-EU-AE`.
- **D14** Sender identification: if the sender has neither `vat_id` nor `legal_registration_id`, the build prints a warning. EN 16931 validators then report BR-CO-26, because the Steuernummer alone does not satisfy it. This is common for § 19 small businesses, so it is a warning, not an error.
- **D15** Validation tools: the XSD check runs on every build and in the tests. The tests also run veraPDF (`verapdf` on PATH or `VERAPDF`) and the Mustang CLI (`MUSTANG_CLI` pointing to the jar, plus `java`) when present, and skip with an explicit reason otherwise. The KoSIT validator is not wired up.

## Answers to the open questions

1. `AFRelationship` is `Alternative` for profile EN 16931. drafthorse sets it that way (`Data` only for MINIMUM / BASIC WL), and test R16 checks it.
2. There is no CI standard yet. The tests support veraPDF and Mustang (D15), but CI installs neither, so these two tests skip there with a visible reason (`pytest -rs`). Adding the Mustang jar to CI would cover both R15 and R19.
3. The address field follows DIN 5008 Form B: 45 mm from the top, 20 mm from the left, 85 x 45 mm, with a 17.7 mm return/notes zone. A test checks that the recipient lines lie 62.7-90 mm from the top. The rendered first page is in `tests/fixtures/generator/invoice-2026-007-page1.png`. It has been checked on screen, not yet on paper in a window envelope.

## Non-goals

- UBL / pure XRechnung output, Peppol sending, sending e-mails.
- Reading or importing foreign invoices (see `rechnung_lesen.py`).
- Credit notes, cancellations (Stornorechnung), prepayments, partial invoices, discounts and surcharges at document level, Skonto, structured payment references (RF), SEPA direct debit.
- Currencies other than EUR (the schema allows the field, only EUR is tested).
- Tax advice. The tool checks form, not whether an exemption legally applies.
- Invoice archiving, numbering service, customer database, GUI.
- Digital signatures on the PDF.

## Open questions for the implementer to decide and record under Decisions

1. Does the chosen library need `AFRelationship` to be `Data` or `Alternative` for the profile EN 16931 (R16)?
2. Which tool is the project's standard for PDF/A validation in CI (verapdf, Mustang)?
3. Are the DIN 5008 address window dimensions satisfied in the WeasyPrint template (a visual check on a printed or rendered page is needed once; add the rendered PNG to the test fixtures)?
