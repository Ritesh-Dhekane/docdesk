"""CSV export that is safe to open in a spreadsheet.

A cell that starts with = + - @ (or a tab or carriage return) can run as a formula, including
formulas that read other cells or call out to the network. Text cells that start that way get a
leading apostrophe, which spreadsheets show as plain text. Amounts are the one exception: they are
written only from validated decimals, so "-12.50" stays a number.
"""

import csv
import io
import re

from docdesk.model import FIELD_NAMES
from docdesk.store import Doc

DANGEROUS = ("=", "+", "-", "@", "\t", "\r")
NUMBER = re.compile(r"-?\d{1,12}(?:\.\d{1,2})?")
AMOUNTS = ("subtotal", "tax", "total")
COLUMNS = ("file", "type", "status", *FIELD_NAMES, "problems")


def cell(value: str, amount: bool = False) -> str:
    if amount and NUMBER.fullmatch(value):
        return value
    return "'" + value if value.startswith(DANGEROUS) else value


def export_documents(docs: list[Doc]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for d in docs:
        ex = d.extraction
        row = [cell(d.name), ex.doc_type.value, d.status]
        row += [cell(ex.value(n) or "", amount=n in AMOUNTS) for n in FIELD_NAMES]
        row.append(cell(" | ".join(ex.problems)))
        writer.writerow(row)
    return out.getvalue()


def export_items(docs: list[Doc]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(("file", "supplier", "issue_date", "description", "quantity", "unit_price", "amount"))
    for d in docs:
        ex = d.extraction
        for i in ex.items:
            writer.writerow([
                cell(d.name), cell(ex.value("supplier") or ""), ex.value("issue_date") or "", cell(i.description),
                cell(i.quantity or "", True), cell(i.unit_price or "", True), cell(i.amount, True),
            ])
    return out.getvalue()
