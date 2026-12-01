"""Invoice arithmetic (R7-R9).

Decimal only, ROUND_HALF_UP to 2 decimals. Line nets are rounded per line;
VAT is computed once per (category, rate) on the sum of that group's line
nets (EN 16931 VAT breakdown, BR-CO-17), never per line.
"""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
HUNDRED = Decimal(100)


def round2(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Line:
    item: object          # schema.Item
    net: Decimal          # quantity x unit price, rounded


@dataclass(frozen=True)
class VatGroup:
    category: str         # S, E, AE
    rate: Decimal
    basis: Decimal        # sum of the group's line nets
    tax: Decimal          # basis x rate / 100, rounded once


@dataclass(frozen=True)
class Totals:
    lines: tuple
    groups: tuple
    net: Decimal
    vat: Decimal
    gross: Decimal
    due: Decimal          # = gross (prepayments are a non-goal)


def compute(items):
    lines = tuple(Line(item, round2(item.quantity * item.unit_price)) for item in items)

    bases = {}                                   # keeps first-seen order of groups
    for line in lines:
        key = (line.item.category, line.item.vat_rate)
        bases[key] = bases.get(key, Decimal(0)) + line.net
    groups = tuple(
        VatGroup(category, rate, basis, round2(basis * rate / HUNDRED))
        for (category, rate), basis in bases.items()
    )

    net = sum((line.net for line in lines), Decimal("0.00"))
    vat = sum((group.tax for group in groups), Decimal("0.00"))
    gross = net + vat
    return Totals(lines, groups, net, vat, gross, gross)
