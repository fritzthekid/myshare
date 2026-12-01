"""Load and validate the sender and invoice YAML files (R1-R6, R11).

All problems of both files are collected and raised together as one
InvoiceError (R4: "all at once, not one by one"); each line names the file,
the key path and the reason (R1). Nothing is rendered before this passes.
"""
import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml

import invoice_reader

from .units import UNIT_CODES

CATEGORIES = ("S", "E", "AE")

# R3: computed totals must not be in the YAML, they would contradict the items.
TOTAL_KEYS_INVOICE = {"net", "vat", "vat_total", "tax", "tax_total", "gross", "total", "totals",
                      "sum", "amount_due", "due_amount", "grand_total", "net_total"}
TOTAL_KEYS_ITEM = {"net", "total", "line_total", "amount", "sum", "gross", "line_net"}


class InvoiceError(Exception):
    """Validation failed; .errors holds one line per problem."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


# --------------------------------------------------------------------------- model

@dataclass(frozen=True)
class Address:
    street: str
    postcode: str
    city: str
    country: str
    addition: str | None = None


@dataclass(frozen=True)
class Sender:
    name: str
    address: Address
    vat_id: str | None
    tax_number: str | None
    legal_registration_id: str | None
    iban: str
    bic: str | None
    account_holder: str
    phone: str | None
    email: str | None
    web: str | None
    footer: str | None
    logo: Path | None


@dataclass(frozen=True)
class Recipient:
    name: str
    address: Address
    vat_id: str | None


@dataclass(frozen=True)
class Item:
    pos: int
    text: str
    quantity: Decimal
    unit: str
    unit_code: str
    unit_price: Decimal
    vat_rate: Decimal
    category: str


@dataclass(frozen=True)
class Invoice:
    number: str
    date: dt.date
    service_date: dt.date | None
    service_period: tuple | None          # (from, to)
    due_date: dt.date
    payment_reference: str
    currency: str
    recipient: Recipient
    items: tuple
    note: str | None
    vat_exemption_reason: str | None


# --------------------------------------------------------------------------- YAML loading

class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys instead of silently keeping the last one."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _load_yaml(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.load(f, Loader=_UniqueKeyLoader)
    except OSError as e:
        raise InvoiceError([f"{path}: cannot read file: {e.strerror}"]) from None
    except yaml.YAMLError as e:
        raise InvoiceError([f"{path}: invalid YAML: {e}"]) from None
    return data


# --------------------------------------------------------------------------- value checkers

class _Checker:
    def __init__(self, source):
        self.source = source
        self.errors = []

    def err(self, path, reason):
        self.errors.append(f"{self.source}: {path or '(top level)'}: {reason}")

    # Each checker returns the converted value, or None after recording an error.

    def text(self, value, path):
        if isinstance(value, bool):
            self.err(path, f"expected text, got {value!r} (YAML reads yes/no/on/off/NO as "
                           "booleans - quote the value)")
            return None
        if not isinstance(value, str):
            self.err(path, f"expected text, got {type(value).__name__} {value!r} (quote it)")
            return None
        if not value.strip():
            self.err(path, "must not be empty")
            return None
        return value.strip()

    def date(self, value, path):
        if isinstance(value, dt.datetime):
            self.err(path, "expected a date (YYYY-MM-DD), got a date with time")
            return None
        if isinstance(value, dt.date):
            return value
        if isinstance(value, str):
            try:
                return dt.date.fromisoformat(value.strip())
            except ValueError:
                pass
        self.err(path, f"expected a date in ISO 8601 form YYYY-MM-DD, got {value!r}")
        return None

    def money(self, value, path):
        """R2: strings or integers only - a YAML float may already have lost precision."""
        if isinstance(value, bool):
            self.err(path, f"expected a money value, got {value!r}")
            return None
        if isinstance(value, float):
            self.err(path, f"money values must not be YAML floats, got {value!r}; "
                           f"quote it, e.g. \"{value:.2f}\"")
            return None
        if isinstance(value, int):
            amount = Decimal(value)
        elif isinstance(value, str):
            try:
                amount = Decimal(value.strip())
            except InvalidOperation:
                self.err(path, f"not a number: {value!r}")
                return None
        else:
            self.err(path, f"expected a quoted money value, got {type(value).__name__}")
            return None
        if not amount.is_finite() or amount < 0:
            self.err(path, f"must be a finite amount >= 0, got {value!r}")
            return None
        return amount

    def _decimal(self, value, path, what):
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            self.err(path, f"expected a {what}, got {value!r}")
            return None
        try:
            number = Decimal(str(value).strip())
        except InvalidOperation:
            self.err(path, f"not a number: {value!r}")
            return None
        if not number.is_finite():
            self.err(path, f"must be finite, got {value!r}")
            return None
        return number

    def quantity(self, value, path):
        q = self._decimal(value, path, "quantity")
        if q is not None and q <= 0:
            self.err(path, f"quantity must be > 0, got {value!r}")
            return None
        return q

    def rate(self, value, path):
        r = self._decimal(value, path, "VAT rate in percent")
        if r is not None and not (0 <= r < 100):
            self.err(path, f"VAT rate must be between 0 and 100, got {value!r}")
            return None
        return r

    def country(self, value, path):
        c = self.text(value, path)
        if c is not None and not re.fullmatch(r"[A-Z]{2}", c):
            self.err(path, f"expected an ISO 3166 two-letter country code like DE, got {c!r}")
            return None
        return c

    def unit(self, value, path):
        u = self.text(value, path)
        if u is not None and u not in UNIT_CODES:
            self.err(path, f"unknown unit {u!r}; allowed: {', '.join(UNIT_CODES)}")
            return None
        return u

    def category(self, value, path):
        c = self.text(value, path)
        if c is not None and c not in CATEGORIES:
            self.err(path, f"unsupported VAT category {c!r}; allowed: {', '.join(CATEGORIES)}")
            return None
        return c

    # ---- mappings

    def mapping(self, data, path, spec, totals=frozenset()):
        """Check keys of a mapping against spec {key: (required, checker)}.

        Returns {key: converted value or None}; missing optional keys are None.
        """
        if not isinstance(data, dict):
            self.err(path, f"expected a mapping (key: value), got {type(data).__name__}")
            return None
        result = {}
        for key in data:
            sub = f"{path}.{key}" if path else str(key)
            if key in totals:
                self.err(sub, "computed totals are not allowed in the YAML, they are calculated "
                              "from the items (R3) - remove this key")
            elif key not in spec:
                self.err(sub, "unknown key")
        for key, (required, check) in spec.items():
            sub = f"{path}.{key}" if path else key
            if key not in data or data[key] is None:
                if required:
                    self.err(sub, "missing mandatory key")
                result[key] = None
            else:
                result[key] = check(data[key], sub)
        return result


# --------------------------------------------------------------------------- sender

def _address_spec(c):
    return {
        "street": (True, c.text),
        "postcode": (True, c.text),
        "city": (True, c.text),
        "country": (True, c.country),
        "addition": (False, c.text),
    }


def _sender(data, c, base_dir):
    contact_spec = {"phone": (False, c.text), "email": (False, c.text), "web": (False, c.text)}
    spec = {
        "name": (True, c.text),
        **_address_spec(c),
        "vat_id": (False, c.text),
        "tax_number": (False, c.text),
        "legal_registration_id": (False, c.text),
        "iban": (True, c.text),
        "bic": (False, c.text),
        "account_holder": (False, c.text),
        "contact": (False, lambda v, p: c.mapping(v, p, contact_spec)),
        "footer": (False, c.text),
        "logo": (False, c.text),
    }
    d = c.mapping(data, "", spec)
    if d is None:
        return None

    # R4: tax number or VAT id of the sender.
    if not d["vat_id"] and not d["tax_number"]:
        c.err("tax_number / vat_id", "missing mandatory content (§ 14 UStG): tax number "
                                     "(Steuernummer) or VAT id (USt-IdNr.) of the sender")

    iban = (d["iban"] or "").replace(" ", "").upper() or None
    if iban and not invoice_reader.iban_valid(iban):     # R6
        c.err("iban", f"IBAN {iban} fails the ISO 13616 mod-97 check")
        iban = None
    bic = (d["bic"] or "").replace(" ", "").upper() or None
    if bic and not re.fullmatch(r"[A-Z0-9]{8}([A-Z0-9]{3})?", bic):
        c.err("bic", f"BIC must have 8 or 11 letters/digits, got {bic!r}")
        bic = None

    logo = None
    if d["logo"]:
        logo = (base_dir / d["logo"]).resolve()
        if not logo.is_file():
            c.err("logo", f"file not found: {logo}")
            logo = None

    if c.errors:
        return None
    contact = d["contact"] or {}
    return Sender(
        name=d["name"],
        address=Address(d["street"], d["postcode"], d["city"], d["country"], d["addition"]),
        vat_id=d["vat_id"], tax_number=d["tax_number"],
        legal_registration_id=d["legal_registration_id"],
        iban=iban, bic=bic, account_holder=d["account_holder"] or d["name"],
        phone=contact.get("phone"), email=contact.get("email"), web=contact.get("web"),
        footer=d["footer"], logo=logo,
    )


# --------------------------------------------------------------------------- invoice

def _invoice(data, c):
    recipient_spec = {"name": (True, c.text), **_address_spec(c), "vat_id": (False, c.text)}
    period_spec = {"from": (True, c.date), "to": (True, c.date)}
    item_spec = {
        "text": (True, c.text),
        "quantity": (True, c.quantity),
        "unit": (True, c.unit),
        "unit_price": (True, c.money),
        "vat": (True, c.rate),
        "vat_category": (False, c.category),
    }

    def items(value, path):
        if not isinstance(value, list):
            c.err(path, f"expected a list of items, got {type(value).__name__}")
            return None
        if not value:
            c.err(path, "missing mandatory content (§ 14 UStG): at least one item")
            return None
        return [c.mapping(v, f"{path}[{i}]", item_spec, TOTAL_KEYS_ITEM)
                for i, v in enumerate(value, 1)]

    spec = {
        "number": (True, c.text),
        "date": (True, c.date),
        "service_date": (False, c.date),
        "service_period": (False, lambda v, p: c.mapping(v, p, period_spec)),
        "due_date": (True, c.date),
        "payment_reference": (False, c.text),
        "currency": (False, c.text),
        "recipient": (True, lambda v, p: c.mapping(v, p, recipient_spec)),
        "items": (True, items),
        "note": (False, c.text),
        "vat_exemption_reason": (False, c.text),
    }
    d = c.mapping(data, "", spec, TOTAL_KEYS_INVOICE)
    if d is None:
        return None

    # R4: service date or period.
    if d["service_date"] is None and d["service_period"] is None and "service_date" not in data \
            and "service_period" not in data:
        c.err("service_date / service_period",
              "missing mandatory content (§ 14 UStG): service date or service period")
    if "service_date" in data and "service_period" in data:
        c.err("service_date / service_period", "give either service_date or service_period, not both")

    # R5: date order.
    if d["date"] and d["due_date"] and d["due_date"] < d["date"]:
        c.err("due_date", f"due date {d['due_date']} is before the invoice date {d['date']}")
    period = d["service_period"]
    if period and period["from"] and period["to"] and period["from"] > period["to"]:
        c.err("service_period", f"from {period['from']} is after to {period['to']}")

    currency = d["currency"] or "EUR"
    if not re.fullmatch(r"[A-Z]{3}", currency):
        c.err("currency", f"expected an ISO 4217 code like EUR, got {currency!r}")

    # R11: VAT categories.
    reason = d["vat_exemption_reason"]
    recipient = d["recipient"] or {}
    checked_items = [i for i in (d["items"] or []) if i]
    categories = set()
    for n, item in enumerate(d["items"] or [], 1):
        if not item:
            continue
        cat = item["vat_category"] or "S"
        categories.add(cat)
        rate = item["vat"]
        path = f"items[{n}].vat"
        if rate is None:
            continue
        if cat == "S" and rate == 0:
            c.err(path, "standard rate (S) needs a rate > 0; for § 19 UStG use vat_category: E")
        if cat in ("E", "AE") and rate != 0:
            c.err(path, f"category {cat} requires vat: 0, got {rate}")
    if {"E", "AE"} <= categories:
        c.err("items", "mixing exempt (E) and reverse charge (AE) items in one invoice is not "
                       "supported (one vat_exemption_reason per invoice)")
    if categories & {"E", "AE"} and not reason:
        c.err("vat_exemption_reason", "missing mandatory content (§ 14 UStG): VAT exemption note "
                                      "(e.g. 'Gemäß § 19 UStG wird keine Umsatzsteuer berechnet.' "
                                      "or the reverse charge note)")
    if reason and not categories & {"E", "AE"}:
        c.err("vat_exemption_reason", "only allowed with vat_category E or AE items")
    if "AE" in categories and not recipient.get("vat_id"):
        c.err("recipient.vat_id", "missing mandatory content: reverse charge (AE) requires the "
                                  "recipient's VAT id")

    if c.errors:
        return None
    return Invoice(
        number=d["number"],
        date=d["date"],
        service_date=d["service_date"],
        service_period=(period["from"], period["to"]) if period else None,
        due_date=d["due_date"],
        payment_reference=d["payment_reference"] or d["number"],
        currency=currency,
        recipient=Recipient(
            name=recipient["name"],
            address=Address(recipient["street"], recipient["postcode"], recipient["city"],
                            recipient["country"], recipient["addition"]),
            vat_id=recipient["vat_id"],
        ),
        items=tuple(
            Item(pos=n, text=i["text"], quantity=i["quantity"], unit=i["unit"],
                 unit_code=UNIT_CODES[i["unit"]], unit_price=i["unit_price"], vat_rate=i["vat"],
                 category=i["vat_category"] or "S")
            for n, i in enumerate(checked_items, 1)
        ),
        note=d["note"],
        vat_exemption_reason=reason,
    )


# --------------------------------------------------------------------------- entry point

def load(invoice_path, sender_path):
    """Return (Invoice, Sender) or raise InvoiceError with all problems of both files."""
    invoice_path, sender_path = Path(invoice_path), Path(sender_path)
    errors = []
    sc = _Checker(sender_path)
    ic = _Checker(invoice_path)
    sender = invoice = None
    try:
        sender = _sender(_load_yaml(sender_path), sc, sender_path.parent)
    except InvoiceError as e:
        errors += e.errors
    try:
        invoice = _invoice(_load_yaml(invoice_path), ic)
    except InvoiceError as e:
        errors += e.errors
    errors += sc.errors + ic.errors
    if errors:
        raise InvoiceError(errors)
    return invoice, sender
