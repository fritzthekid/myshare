"""HTML template -> PDF/A-3b via Jinja2 + WeasyPrint (R12-R14, D4).

The template directory holds all layout and all German labels (D7);
this module only passes data and formatting filters to it.
"""
import base64

import jinja2
from weasyprint import HTML

from . import fmt

TEMPLATE_FILE = "invoice.html"


def _environment(template_dir):
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(template_dir)),
        autoescape=jinja2.select_autoescape(["html"]),
        undefined=jinja2.StrictUndefined,          # a typo in the template fails loudly
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(money=fmt.money, price=fmt.price, number=fmt.number,
                       date=fmt.date, iban=fmt.iban)
    return env


def render_html(invoice, sender, totals, template_dir, girocode_png=None):
    template = _environment(template_dir).get_template(TEMPLATE_FILE)
    return template.render(
        invoice=invoice,
        sender=sender,
        totals=totals,
        logo_url=sender.logo.as_uri() if sender.logo else None,
        girocode_url=("data:image/png;base64," + base64.b64encode(girocode_png).decode()
                      if girocode_png else None),
    )


def render_pdf(invoice, sender, totals, template_dir, girocode_png=None):
    """Return a PDF/A-3b document (bytes); all fonts are embedded by WeasyPrint."""
    html = render_html(invoice, sender, totals, template_dir, girocode_png)
    return HTML(string=html, base_url=str(template_dir)).write_pdf(pdf_variant="pdf/a-3b")
