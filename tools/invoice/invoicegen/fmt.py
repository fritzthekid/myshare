"""German number and date formatting for the PDF (R13).

The XML uses plain ISO / decimal formats; these helpers are only for the
human-readable side.
"""
from decimal import ROUND_HALF_UP, Decimal


def _group(int_part):
    """Insert '.' as thousands separator: '1249' -> '1.249'."""
    out = []
    while len(int_part) > 3:
        out.insert(0, int_part[-3:])
        int_part = int_part[:-3]
    out.insert(0, int_part)
    return ".".join(out)


def _de(value, min_decimals, max_decimals=None):
    value = Decimal(value)
    if max_decimals is not None:
        value = value.quantize(Decimal(1).scaleb(-max_decimals), ROUND_HALF_UP)
    text = format(value, "f")
    sign = "-" if text.startswith("-") else ""
    text = text.lstrip("-")
    int_part, _, frac = text.partition(".")
    frac = frac.rstrip("0")
    frac = frac.ljust(min_decimals, "0")
    result = sign + _group(int_part)
    return result + ("," + frac if frac else "")


def money(value, symbol="€"):
    """1249.5 -> '1.249,50 €' (always two decimals)."""
    text = _de(value, 2, 2)
    return f"{text} {symbol}" if symbol else text


def price(value):
    """Unit price: at least two decimals, more if the input has more (0.125 -> '0,125')."""
    return _de(value, 2)


def number(value):
    """Quantity or rate without needless zeros: 3 -> '3', 12.50 -> '12,5', 1.125 -> '1,125'."""
    return _de(value, 0)


def date(value):
    """date(2026, 12, 1) -> '01.12.2026'."""
    return value.strftime("%d.%m.%Y")


def iban(value):
    """Group an IBAN in blocks of four for reading."""
    return " ".join(value[i:i + 4] for i in range(0, len(value), 4))


def parse_money(text):
    """Inverse of money() for tests and R20: '1.249,50 €' -> Decimal('1249.50')."""
    cleaned = text.replace("€", "").strip().replace(".", "").replace(",", ".")
    return Decimal(cleaned)
