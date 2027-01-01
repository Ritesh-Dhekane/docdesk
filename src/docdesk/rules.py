"""Rules that read a document: its type, its fields and its line items.

Every value comes with a confidence and the page, line and character span it was read from.
The confidence is a plain score set by how the value was found (a label on the same line and a
strict pattern is high; a guess from position is low). It is not a probability. Nothing is guessed:
when no rule finds a value, the field is left out.
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from docdesk.model import Extraction, Field, LineItem, Place

Pages = list[list[str]]

MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
AMOUNT = r"-?\d[\d.,]*[.,]\d{2}(?!\d)"
MONEY_TAIL = re.compile(rf"(?P<cur>£|\$|€|Rs\.?\s?|[A-Z]{{3}}\s)?\s*(?P<amt>{AMOUNT})\s*(?P<cur2>[A-Z]{{3}})?\s*$")
CURRENCIES = {"£": "GBP", "$": "USD", "€": "EUR", "RS": "INR", "RS.": "INR", "₹": "INR"}
CODES = ("GBP", "USD", "EUR", "INR")

# --- document type ------------------------------------------------------------------------------------------------

TITLES = {
    "invoice": re.compile(r"^\s*(?:tax\s+)?invoice(?:\s*\(page.*\))?\s*$", re.I),
    "receipt": re.compile(r"^\s*(?:sales\s+)?receipt\s*$", re.I),
    "bill": re.compile(r"^\s*(?:statement|bill|your bill|utility bill)\s*$", re.I),
}
HINTS = {
    "invoice": [r"\binvoice\s*(?:no|number|#)", r"\bbill to\b", r"\bvat reg", r"\bpayment terms\b"],
    "receipt": [r"thank you for your purchase", r"\bpaid by\b", r"\bchange due\b", r"\breceipt\s*(?:no|number|#)"],
    "bill": [r"\bbilling period\b", r"\b(?:bill|statement)\s*(?:no|number)\b", r"\bpayment due by\b", r"\baccount\b"],
    "letter": [r"^\s*dear\b", r"\byours\s+(?:sincerely|faithfully|truly)\b", r"^\s*(?:kind|best)\s+regards\b", r"^\s*re:"],
}


def classify(pages: Pages) -> Field:
    lines = [ln for page in pages for ln in page]
    scores = dict.fromkeys(HINTS, 0.0)
    where: dict[str, Place] = {}
    for n, line in enumerate(pages[0][:12], 1):
        for kind, title in TITLES.items():
            if title.match(line):
                scores[kind] += 4
                where.setdefault(kind, Place(1, n, 0, len(line)))
    text = "\n".join(lines)
    for kind, patterns in HINTS.items():
        for pattern in patterns:
            if re.search(pattern, text, re.I | re.M):
                scores[kind] += 1.5 if kind == "letter" else 1
    ranked = sorted(scores, key=lambda k: scores[k], reverse=True)
    best, second = ranked[0], ranked[1]
    if scores[best] == 0:
        return Field("unknown", 0.0)
    margin = scores[best] - scores[second]
    return Field(best, round(min(0.97, 0.45 + 0.13 * margin), 2), where.get(best), note=f"scores {scores}")


# --- values -------------------------------------------------------------------------------------------------------

def parse_amount(text: str) -> Decimal | None:
    """'1,234.50', '1.234,50' and '12,50' all work; anything without two decimals is refused."""
    match = re.fullmatch(AMOUNT, text.strip())
    if not match:
        return None
    body = text.strip()
    cut = max(body.rfind("."), body.rfind(","))
    whole = re.sub(r"[.,]", "", body[:cut])
    try:
        return Decimal(f"{whole}.{body[cut + 1:]}")
    except InvalidOperation:
        return None


DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "iso"),
    (re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b"), "numeric"),
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b"), "dmy-name"),
    (re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,\s+(\d{4})\b"), "mdy-name"),
]


def find_date(text: str) -> tuple[date, float, int, int] | None:
    """First date in the text: (date, confidence, start, end). Numeric day/month dates that could be
    read either way are taken as day first and given a low confidence so a person checks them."""
    best: tuple[int, date, float, int] | None = None
    for pattern, kind in DATE_PATTERNS:
        for m in pattern.finditer(text):
            parsed = _date(kind, m.groups())
            if parsed and (best is None or m.start() < best[0]):
                best = (m.start(), parsed[0], parsed[1], m.end())
    return None if best is None else (best[1], best[2], best[0], best[3])


def _date(kind: str, g: tuple[str, ...]) -> tuple[date, float] | None:
    try:
        if kind == "iso":
            return date(int(g[0]), int(g[1]), int(g[2])), 0.95
        if kind == "numeric":
            first, second, year = int(g[0]), int(g[1]), int(g[2])
            if first > 12:
                return date(year, second, first), 0.95
            if second > 12:
                return date(year, first, second), 0.95
            return date(year, second, first), 0.95 if first == second else 0.7
        month = MONTHS.get((g[1] if kind == "dmy-name" else g[0])[:3].lower())
        if month is None:
            return None
        day = int(g[0] if kind == "dmy-name" else g[1])
        return date(int(g[2]), month, day), 0.95
    except ValueError:
        return None


# --- labelled values ----------------------------------------------------------------------------------------------

NUMBER_LABELS = {
    "invoice": r"(?:invoice|inv\.?)\s*(?:number|num|no\.?|#)",
    "receipt": r"receipt\s*(?:number|no\.?|#)",
    "bill": r"(?:bill|statement|account)\s*(?:number|no\.?|#)",
    "letter": r"(?:our\s+)?ref(?:erence)?(?:\s*(?:number|no\.?))?",
}
NUMBER_VALUE = r"(?=[A-Z0-9/._-]*\d)[A-Z0-9][A-Z0-9/._-]{2,}"
ISSUE_LABEL = r"(?:invoice\s+date|date\s+of\s+issue|issue\s+date|issued|bill\s+date|statement\s+date|receipt\s+date|date)"
DUE_LABEL = r"(?:due\s+date|payment\s+due(?:\s+by)?|due\s+by|due|pay\s+by|payable\s+by)"
# an invoice or receipt number that may share the line with a date
NUMBER_FIRST = r"(?:(?:invoice|receipt|bill|statement)\s*(?:number|num|no\.?|#)\s*[:#.\-]?\s*\S+\s{2,})?"
SUPPLIER_LABEL = r"(?:from|supplier|vendor|sold\s+by|issued\s+by|billed\s+from)"


def _labelled(pages: Pages, label: str, value: str, flags: int = re.I) -> tuple[str, Place, bool] | None:
    """First line that starts with the label followed by a value. The flag tells if the value was on
    the same line (True) or on the line below the label (False)."""
    same = re.compile(rf"^\s*{label}\s*[:#.\-]?\s*(?P<v>{value})", flags)
    alone = re.compile(rf"^\s*{label}\s*[:#.\-]?\s*$", flags)
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            if m := same.match(line):
                return m["v"], Place(p, n, m.start("v"), m.end("v")), True
            if alone.match(line) and n < len(lines) and (below := re.match(rf"\s*(?P<v>{value})", lines[n], flags)):
                return below["v"], Place(p, n + 1, below.start("v"), below.end("v")), False
    return None


def _date_field(pages: Pages, label: str) -> Field | None:
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            m = re.match(rf"^\s*{NUMBER_FIRST}{label}\s*[:.\-]?\s*(?=\S)", line, re.I)
            if m and (found := find_date(line[m.end():])):
                day, confidence, start, end = found
                offset = m.end()
                return Field(day.isoformat(), confidence, Place(p, n, offset + start, offset + end),
                             note="day and month could be read either way; read as day first" if confidence < 0.9 else "")
    return None


def _standalone_date(pages: Pages) -> Field | None:
    """Letters: a line that holds only a date, near the top of the first page."""
    for n, line in enumerate(pages[0][:12], 1):
        found = find_date(line)
        if found and not line[: found[2]].strip() and not line[found[3]:].strip():
            day, confidence, start, end = found
            return Field(day.isoformat(), min(confidence, 0.85), Place(1, n, start, end))
    return None


def _supplier(pages: Pages) -> Field | None:
    labelled = _labelled(pages, SUPPLIER_LABEL, r"[A-Za-z][^\n]{2,}?(?=\s*$)")
    if labelled:
        value, place, same = labelled
        return Field(value.strip(), 0.9 if same else 0.8, place)
    skip = re.compile(r"^\s*(?:tax\s+)?(?:invoice|receipt|statement|bill|your bill|date|dear)\b|^\s*[\d\W]*$"
                      r"|^\s*(?:\[.*\]|<.*>|(?:company\s+|your\s+)?logo(?:\s+here)?)\s*$", re.I)  # placeholder where a logo goes
    lines = pages[0]
    for n, line in enumerate(lines[:4], 1):
        if skip.match(line):
            continue
        nxt = lines[n] if n < len(lines) else ""
        company = re.search(r"\b(?:ltd|limited|inc|llc|gmbh|co|company|traders|stores?|services|council|solicitors|bakery)\b", line, re.I)
        address = re.search(r"\d", nxt) or re.search(r"\d", lines[n + 1] if n + 1 < len(lines) else "")
        confidence = 0.9 if company or address else 0.6
        if n > 1:
            confidence = min(confidence, 0.6)  # something else came before it
        return Field(line.strip(), confidence, Place(1, n, len(line) - len(line.lstrip()), len(line.rstrip())))
    return None


def _number(pages: Pages, kind: str) -> Field | None:
    kinds = [kind] if kind == "letter" else [kind, *(k for k in ("invoice", "receipt", "bill") if k != kind)]
    for k in kinds:
        found = _labelled(pages, NUMBER_LABELS[k], NUMBER_VALUE)
        if found:
            value, place, same = found
            base = 0.95 if k == kind else 0.8
            return Field(value, base if same else base - 0.1, place)
    return None


# --- money --------------------------------------------------------------------------------------------------------

MARK = rf"(?:£|\$|€|₹|Rs\.?|(?:{'|'.join(CODES)})\b)"  # a currency symbol or code
# "amount payable" counts only with the amount right after it, not in "amount payable within 30 days ..."
PAYABLE = rf"(?:total\s+)?amount\s+payable(?=\s*[:\-]?\s*{MARK}?\s*\d[\d.,]*(?:\s*/-)?\s*(?:[A-Z]{{3}})?\s*$)"
TOTAL = rf"(?:{PAYABLE}|total\s+amount\s+due|total\s+due|total\s+paid|grand\s+total|amount\s+to\s+pay|amount\s+due|balance\s+due|total)"
SUBTOTAL = r"(?:sub\s*-?\s*total|net\s+total|total\s+before\s+tax|total\s+excl\w*\.?(?:\s+\w+)?)"
TAX = r"(?:vat|gst|sales\s+tax|mwst|tax(?:\s+included)?)"


def _money_lines(pages: Pages, label: str) -> list[tuple[Decimal, Place, str]]:
    """Lines that start with the label and end with an amount: (amount, place of the amount, currency hint)."""
    found = []
    start = re.compile(rf"^\s*{label}\b", re.I)
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            head = start.match(line)
            tail = MONEY_TAIL.search(line.rstrip()) if head else None
            amount = parse_amount(tail["amt"]) if tail else None
            if head and tail and amount is not None and tail.start("amt") >= head.end():
                hint = (tail["cur"] or tail["cur2"] or "").strip().upper()
                found.append((amount, Place(p, n, tail.start("amt"), tail.end("amt")), hint))
    return found


def _money_field(pages: Pages, label: str, last: bool = True) -> tuple[Field, str] | None:
    found = _money_lines(pages, label)
    if not found:
        return None
    amount, place, hint = found[-1] if last else found[0]
    return Field(f"{amount:.2f}", 0.95, place), hint


def _whole_total(pages: Pages) -> tuple[Field, str] | None:
    """A total with no decimals: the line must hold only the label, a currency and the number.
    Without a currency it could be a count or a year, so it is not trusted unless the sums confirm it."""
    pattern = re.compile(rf"^\s*{TOTAL}\s*[:\-]?\s*(?P<cur>{MARK})?\s*(?P<amt>\d+(?:,\d{{2,3}})*)(?:\s*/-)?"
                         rf"\s*(?P<cur2>{'|'.join(CODES)})?\s*$", re.I)
    found = [(m, Place(p, n, m.start("amt"), m.end("amt")))
             for p, lines in enumerate(pages, 1) for n, line in enumerate(lines, 1) if (m := pattern.match(line))]
    if not found:
        return None
    m, place = ([f for f in found if f[0]["cur"] or f[0]["cur2"]] or found)[-1]
    hint = (m["cur"] or m["cur2"] or "").upper()
    amount = Decimal(m["amt"].replace(",", ""))
    note = "" if hint else "written with no decimals and no currency"
    return Field(f"{amount:.2f}", 0.85 if hint else 0.6, place, note=note), hint


def _tax_field(pages: Pages) -> Field | None:
    found = [f for f in _money_lines(pages, TAX) if f[0] >= 0]
    if not found:
        return None
    total = sum((f[0] for f in found), Decimal(0))
    first = found[0][1]
    if len(found) > 1:
        return Field(f"{total:.2f}", 0.85, first, note=f"sum of {len(found)} tax lines")
    return Field(f"{total:.2f}", 0.95, first)


def _currency(pages: Pages, hint: str, place: Place | None = None) -> Field | None:
    if hint:
        code = CURRENCIES.get(hint) or (hint if hint in CODES else None)
        if code:
            return Field(code, 0.95, place)
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            for m in re.finditer(r"£|\$|€|\bRs\.|\b(?:GBP|USD|EUR|INR)\b", line):
                token = m.group().upper()
                return Field(CURRENCIES.get(token) or token, 0.7, Place(p, n, m.start(), m.end()),
                             note="currency seen in the text but not next to the total")
    return None


# --- line items ---------------------------------------------------------------------------------------------------

HEADER = re.compile(r"^\s*(?:item|description)\b.*\b(?:qty|quantity|amount|price|total)\b", re.I)
TABLE_END = re.compile(rf"^\s*(?:{SUBTOTAL}|{TOTAL}|{TAX}|discount|shipping)\b", re.I)
RULE = re.compile(r"^\s*[-=_]{5,}\s*$")
NUMERIC = re.compile(rf"^{AMOUNT}$|^\d+(?:[.,]\d+)?$")
QTY_LINE = re.compile(rf"^\s*(?P<qty>\d+(?:[.,]\d+)?)\s*[x×]\s*(?P<unit>{AMOUNT})\s+(?P<amt>{AMOUNT})\s*$")


def _items(pages: Pages) -> list[LineItem]:
    items: list[LineItem] = []
    for p, lines in enumerate(pages, 1):
        in_table = False
        rules = 0
        pending: tuple[str, int] | None = None
        headed = any(HEADER.match(line) for line in lines)  # receipts have no header: rules frame the items
        if not headed and not any(RULE.match(line) for line in lines):
            items += _items_above_total(lines, p)
            continue
        for n, line in enumerate(lines, 1):
            if not in_table:
                in_table = bool(HEADER.match(line)) if headed else bool(RULE.match(line))
                rules = 0 if headed else 1
                continue
            if RULE.match(line):
                rules += 1
                if rules > 1:
                    in_table = False
                continue
            if TABLE_END.match(line):
                in_table = False
                continue
            if pending and (m := QTY_LINE.match(line)):
                place = Place(p, n, m.start("amt"), m.end("amt"))
                if item := _item(pending[0], m["qty"], m["unit"], m["amt"], place):
                    items.append(item)
                pending = None
                continue
            item = _item_from_columns(line, p, n)
            if item:
                items.append(item)
                pending = None
            else:
                pending = (line.strip(), n)
    return items


def _items_above_total(lines: list[str], page: int) -> list[LineItem]:
    """A table with no header and no ruled lines: the unbroken run of item rows just above the first total."""
    end = next((i for i, line in enumerate(lines) if TABLE_END.match(line)), 0)
    items: list[LineItem] = []
    for i in range(end - 1, -1, -1):
        if item := _item_from_columns(lines[i], page, i + 1):
            items.insert(0, item)
        elif items or lines[i].strip():
            break
    return items


def _item_from_columns(line: str, page: int, number: int) -> LineItem | None:
    columns = [c for c in re.split(r"\s{2,}", line.strip()) if c]
    columns[1:] = [re.sub(r"^Rs\.?\s*(?=\d)", "", c) for c in columns[1:]]
    if len(columns) < 2 or not all(NUMERIC.match(c) for c in columns[1:]) or len(columns) > 4:
        return None
    numbers = columns[1:]
    start = line.rfind(numbers[-1])
    place = Place(page, number, start, start + len(numbers[-1]))
    if len(numbers) == 3:
        return _item(columns[0], numbers[0], numbers[1], numbers[2], place)
    if len(numbers) == 2:
        return _item(columns[0], None, numbers[0], numbers[1], place)
    return _item(columns[0], None, None, numbers[0], place)


def _item(description: str, qty: str | None, unit: str | None, amount: str, place: Place) -> LineItem | None:
    total = parse_amount(amount)
    if total is None:
        return None
    confidence = 0.9
    unit_value = parse_amount(unit) if unit else None
    qty_value = Decimal(qty.replace(",", ".")) if qty else None
    if qty_value is not None and unit_value is not None and qty_value * unit_value != total:
        confidence = 0.5
    return LineItem(description.strip(), f"{total:.2f}", qty, None if unit_value is None else f"{unit_value:.2f}", confidence, place)


# --- put it together ---------------------------------------------------------------------------------------------

def extract_fields(pages: Pages) -> Extraction:
    kind = classify(pages)
    ex = Extraction(kind)
    fields = ex.fields
    t = kind.value
    if supplier := _supplier(pages):
        fields["supplier"] = supplier
    if t in NUMBER_LABELS and (number := _number(pages, t)):
        fields["number"] = number
    issue = _date_field(pages, ISSUE_LABEL) if t != "letter" else None
    if issue is None:
        issue = _standalone_date(pages)
    if issue is None:
        issue = _date_field(pages, ISSUE_LABEL)
    if issue:
        fields["issue_date"] = issue
    if t in ("invoice", "bill") and (due := _date_field(pages, DUE_LABEL)):
        fields["due_date"] = due
    if t in ("invoice", "receipt", "bill"):
        total = _money_field(pages, TOTAL) or _whole_total(pages)
        if total:
            fields["total"] = total[0]
        if sub := _money_field(pages, SUBTOTAL):
            fields["subtotal"] = sub[0]
        if tax := _tax_field(pages):
            fields["tax"] = tax
        if currency := _currency(pages, total[1] if total else "", total[0].place if total else None):
            fields["currency"] = currency
        ex.items = _items(pages)
    return ex
