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

# "INVOICE CH-66" or "Invoice: PB 4471 of ...": the number needs a capital prefix that is not a month, year or code
TITLE_NUMBER = re.compile(r"^\s*(?i:(?:tax\s+)?invoice)\s*[:#]?\s+(?P<v>(?!(?:PO|NO|VAT|GST|GBP|USD|EUR|INR)\b|[A-Z]+ (?:19|20)\d\d\b)"
                          r"[A-Z]{1,4}[-/ ]?\d{2,}(?:[-/][A-Z0-9]+)*)(?=\s+of\s|\s{2,}|\s*$)")
OWN_NUMBER = re.compile(r"^\s*invoice\s*(?:number|no\.?|#)\s*:?\s*\S*\d", re.I)
TITLES = {
    "invoice": re.compile(r"^\s*(?:tax\s+)?invoice(?:\s*\(page.*\))?\s*$", re.I),
    "receipt": re.compile(r"^\s*(?:(?:sales|cash)\s+)?receipt\s*$", re.I),
    "bill": re.compile(r"^\s*(?:statement|bill|(?:your|utility|electricity|water|gas|phone)\s+bill)\s*$", re.I),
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
        if TITLE_NUMBER.match(line):
            scores["invoice"] += 4
            where.setdefault("invoice", Place(1, n, 0, len(line)))
    if not where and any(OWN_NUMBER.match(line) for line in pages[0][:12]):
        scores["invoice"] += 3  # no title, but it gives its own invoice number: a letter-like invoice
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
    "invoice": r"(?:invoice|inv\.?)\s*(?:number|num|no\.?|#|ref(?:erence)?)",
    "receipt": r"receipt\s*(?:number|no\.?|#)",
    "bill": r"(?:(?:bill|statement|account)\s*(?:number|no\.?|#)|bill\s+ref(?:erence)?)",
    "letter": r"(?:our\s+)?ref(?:erence)?(?:\s*(?:number|no\.?))?",
}
# digits may be written in groups ("4400 1182 93"), but only when nothing else follows closely on the line
NUMBER_VALUE = r"(?:\d{2,}(?: \d{2,})+(?=\s{2,}|\s*$)|(?=[A-Z0-9/._-]*\d)[A-Z0-9][A-Z0-9/._-]{2,})"
ISSUE_LABEL = r"(?:invoice\s+date|date\s+of\s+issue|issue\s+date|issued|bill\s+date|statement\s+date|receipt\s+date|raised(?:\s+on)?|dated|date)"
DUE_LABEL = r"(?:due\s+date|payment\s+due(?:\s+by)?|due\s+by|due|pay\s+by|payable\s+by)"
# an invoice or receipt number that may share the line with a date
NUMBER_FIRST = r"(?:(?:(?:invoice|receipt|bill|statement)\s*(?:number|num|no\.?|#)|our\s+ref(?:erence)?)\s*[:#.\-]?\s*\S+\s{2,})?"
# dates with no label of their own: "Receipt no 5   12/05/2026 14:32" and "Invoice: PB 4471 of 21 Sept 2026"
BESIDE_RECEIPT = re.compile(r"^\s*receipt\s*(?:number|no\.?|#)\s*[:#]?\s*\S+\s{2,}(?=.*\d{4}(?:\s+\d{1,2}:\d{2})?\s*$)", re.I)
INVOICE_OF = re.compile(TITLE_NUMBER.pattern + r"\s+of\s+")
# "... when paying. Due by 14 July 2026." The sentence has to start with the words and end with the date.
DUE_SENTENCE = re.compile(r"\.\s+(?:payment\s+(?:is\s+)?)?(?:due|payable|pay)\s+(?:by|on)\s+", re.I)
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


def _date_after(pages: Pages, before: re.Pattern[str], whole: bool = False) -> Field | None:
    """A date that comes right after the pattern. With `whole`, the sentence has to end with it."""
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            m = before.search(line)
            if m and (found := find_date(line[m.end():])):
                day, confidence, start, end = found
                if start == 0 and (not whole or re.match(r"\s*(?:\.(?:\s|$)|$)", line[m.end() + end:])):
                    return Field(day.isoformat(), confidence, Place(p, n, m.end(), m.end() + end))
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
        if k != kind and kind == "invoice":
            for p, lines in enumerate(pages, 1):
                for n, line in enumerate(lines, 1):
                    if m := TITLE_NUMBER.match(line):
                        return Field(m["v"], 0.9, Place(p, n, m.start("v"), m.end("v")))
        found = _labelled(pages, NUMBER_LABELS[k], NUMBER_VALUE)
        if found:
            value, place, same = found
            base = 0.95 if k == kind else 0.8
            return Field(value, base if same else base - 0.1, place)
    if kind == "invoice" and (ref := _labelled(pages, r"our\s+ref(?:erence)?", NUMBER_VALUE)):
        return Field(ref[0], 0.7, ref[1], note="taken from 'Our ref', which may not be the invoice number")
    return None


# --- money --------------------------------------------------------------------------------------------------------

MARK = rf"(?:£|\$|€|₹|Rs\.?|(?:{'|'.join(CODES)})\b)"  # a currency symbol or code
# "amount payable" counts only with the amount right after it, not in "amount payable within 30 days ..."
PAYABLE = rf"(?:total\s+)?amount\s+payable(?=\s*[:\-]?\s*{MARK}?\s*\d[\d.,]*(?:\s*/-)?\s*(?:[A-Z]{{3}})?\s*$)"
TOTAL = rf"(?:{PAYABLE}|total\s+amount\s+due|total\s+due|total\s+paid|grand\s+total|amount\s+to\s+pay|amount\s+due|balance\s+due|total)"
SUBTOTAL = r"(?:sub\s*-?\s*total|net\s+total|total\s+before\s+tax|total\s+excl\w*\.?(?:\s+\w+)?)"
TAX = r"(?:vat|gst|sales\s+tax|mwst|tax(?:\s+included)?)"
TAX_RATE = TAX + r"(?:\s*\(?@?\s*\d+(?:\.\d+)?\s*%\)?)?"
WHOLE = r"\d+(?:,\d{2,3})*"
# "The amount payable is £175.00." Needs a currency, and nothing after the amount in that sentence.
SENTENCE_TOTAL = re.compile(rf"(?:^|\.)\s*the\s+(?:total\s+)?amount\s+(?:payable|due)\s+is\s+(?P<cur>{MARK})\s*(?P<amt>{AMOUNT})(?=\.?\s*$|\.\s)", re.I)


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


def _whole_lines(pages: Pages, label: str) -> list[tuple[Decimal, Place, str]]:
    """Lines that hold only the label, maybe a currency, and a number with no decimals."""
    pattern = re.compile(rf"^\s*{label}\s*[:\-]?\s*(?P<cur>{MARK})?\s*(?P<amt>{WHOLE})(?:\s*/-)?"
                         rf"\s*(?P<cur2>{'|'.join(CODES)})?\s*$", re.I)
    return [(Decimal(m["amt"].replace(",", "")), Place(p, n, m.start("amt"), m.end("amt")), (m["cur"] or m["cur2"] or "").upper())
            for p, lines in enumerate(pages, 1) for n, line in enumerate(lines, 1) if (m := pattern.match(line))]


def _whole_total(pages: Pages) -> tuple[Field, str] | None:
    """Without a currency a whole number could be a count or a year, so it is not trusted unless the sums confirm it."""
    found = _whole_lines(pages, TOTAL)
    if not found:
        return None
    amount, place, hint = ([f for f in found if f[2]] or found)[-1]
    note = "" if hint else "written with no decimals and no currency"
    return Field(f"{amount:.2f}", 0.85 if hint else 0.6, place, note=note), hint


def _sentence_total(pages: Pages) -> tuple[Field, str] | None:
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            m = SENTENCE_TOTAL.search(line)
            if m and (amount := parse_amount(m["amt"])) is not None:
                return Field(f"{amount:.2f}", 0.9, Place(p, n, m.start("amt"), m.end("amt"))), m["cur"].upper()
    return None


def _whole_sums(pages: Pages, total: Field) -> dict[str, Field]:
    """Subtotal and tax with no decimals, taken only when together they make exactly the total."""
    sub, tax = _whole_lines(pages, SUBTOTAL), _whole_lines(pages, TAX_RATE)
    if not sub or not tax:
        return {}
    added = sum((t[0] for t in tax), Decimal(0))
    if sub[-1][0] + added != Decimal(total.value):
        return {}
    return {"subtotal": Field(f"{sub[-1][0]:.2f}", 0.95, sub[-1][1]), "tax": Field(f"{added:.2f}", 0.95, tax[0][1])}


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


def _table_end(lines: list[str]) -> int:
    """The first total-like line with a number in it: a "Tax Invoice" title does not end the items."""
    return next((i for i, line in enumerate(lines)
                 if (TABLE_END.match(line) and re.search(r"\d", line)) or SENTENCE_TOTAL.search(line)), 0)


def _spaced(line: str) -> str:
    """Leader dots ("Hedge cutting . . . . 135.00") become a column gap."""
    return re.sub(r"(?:\s*\.){3,}\s*", "    ", line).strip()


def _whole_items(pages: Pages, target: str) -> list[LineItem]:
    """Item rows with no decimals, taken only when two or more of them add up exactly to the subtotal or total."""
    row = re.compile(rf"^(?P<d>.*?)\s{{2,}}(?:{MARK}\s*)?(?P<amt>{WHOLE}(?:\.\d\d)?)(?:\s*/-)?$")
    for p, lines in enumerate(pages, 1):
        end = _table_end(lines)
        items: list[LineItem] = []
        for i in range(end - 1, -1, -1):
            if m := row.match(_spaced(lines[i])):
                amount = f"{Decimal(m['amt'].replace(',', '')):.2f}"
                at = lines[i].rfind(m["amt"])
                items.insert(0, LineItem(m["d"].strip(), amount, None, None, 0.9, Place(p, i + 1, at, at + len(m["amt"]))))
            elif items or lines[i].strip():
                break
        if len(items) > 1 and sum(Decimal(i.amount) for i in items) == Decimal(target):
            return items
    return []


def _items_above_total(lines: list[str], page: int) -> list[LineItem]:
    """A table with no header and no ruled lines: the unbroken run of item rows just above the first total."""
    end = _table_end(lines)
    items: list[LineItem] = []
    for i in range(end - 1, -1, -1):
        if item := _item_from_columns(lines[i], page, i + 1):
            items.insert(0, item)
        elif items or lines[i].strip():
            break
    return items


def _item_from_columns(line: str, page: int, number: int) -> LineItem | None:
    columns = [c for c in re.split(r"\s{2,}", _spaced(line)) if c]
    columns[1:] = [re.sub(r"^(?:Rs\.?|£|\$|€|₹)\s*(?=\d)", "", c) for c in columns[1:]]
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
    if issue is None and t == "receipt":
        issue = _date_after(pages, BESIDE_RECEIPT)
    if issue is None and t == "invoice":
        issue = _date_after(pages, INVOICE_OF)
    if issue is None:
        issue = _standalone_date(pages)
    if issue is None:
        issue = _date_field(pages, ISSUE_LABEL)
    if issue:
        fields["issue_date"] = issue
    if t in ("invoice", "bill") and (due := _date_field(pages, DUE_LABEL) or _date_after(pages, DUE_SENTENCE, whole=True)):
        fields["due_date"] = due
    if t in ("invoice", "receipt", "bill"):
        total = _money_field(pages, TOTAL) or _whole_total(pages) or _sentence_total(pages)
        if total:
            fields["total"] = total[0]
        if sub := _money_field(pages, SUBTOTAL):
            fields["subtotal"] = sub[0]
        if tax := _tax_field(pages):
            fields["tax"] = tax
        if total and "subtotal" not in fields and "tax" not in fields:
            fields.update(_whole_sums(pages, total[0]))
        if currency := _currency(pages, total[1] if total else "", total[0].place if total else None):
            fields["currency"] = currency
        ex.items = _items(pages)
        target = fields.get("subtotal") or fields.get("total")
        if not ex.items and target:
            ex.items = _whole_items(pages, target.value)
    return ex
