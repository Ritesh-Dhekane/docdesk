"""Questions over the documents.

Two kinds, told apart by the wording:
- "how much ..." questions are answered from the saved fields with exact decimal sums, never from text search;
- everything else is a word search that quotes passages with file and page, or refuses.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from docdesk.search import Hit, Passage, chunk_pages, search
from docdesk.store import Doc

NOT_FOUND = "I could not find that in your documents."
MONTHS = "january february march april may june july august september october november december".split()
MONEY_WORDS = re.compile(r"\bhow much\b|\bwhat (?:did|do|have) we (?:pay|paid|spend|spent)\b|\b(?:total|sum|spent|spend|paid|owe|owed|invoiced|billed|cost)\b", re.I)
RELATIVE = re.compile(r"\b(?:last|this|next|previous|yesterday|today|week|quarter|q[1-4]|ytd|between|since|before|after)\b", re.I)
LEGAL = {"ltd", "limited", "inc", "llc", "gmbh", "co", "company", "plc"}
KINDS = {"invoice": "invoice", "invoices": "invoice", "receipt": "receipt", "receipts": "receipt", "bill": "bill", "bills": "bill"}


@dataclass
class Counted:
    doc_id: int
    name: str
    supplier: str
    doc_type: str
    issued: str
    currency: str
    total: Decimal


@dataclass
class Totals:
    supplier: str | None
    period: str
    counted: list[Counted] = field(default_factory=list)
    sums: dict[str, Decimal] = field(default_factory=dict)  # one exact sum per currency, never mixed
    in_review: list[str] = field(default_factory=list)  # matching documents left out because nobody has checked them
    refusal: str | None = None

    def text(self) -> str:
        if self.refusal:
            return self.refusal
        who = f" from {self.supplier}" if self.supplier else ""
        if not self.counted:
            out = f"No checked documents{who} {self.period}."
        else:
            amounts = " and ".join(f"{cur} {total:,.2f}" for cur, total in sorted(self.sums.items()))
            out = f"{amounts}{who} {self.period}, from {len(self.counted)} document{'s' if len(self.counted) != 1 else ''}."
        if self.in_review:
            out += f" Not counted, still in review: {', '.join(self.in_review)}."
        return out


@dataclass
class Answer:
    kind: str  # totals, passages or refusal
    text: str
    totals: Totals | None = None
    hits: list[Hit] = field(default_factory=list)


def _words(name: str) -> list[str]:
    return [w for w in re.findall(r"[^\W_]+", name.lower()) if w not in LEGAL]


def find_supplier(question: str, suppliers: list[str]) -> tuple[str | None, str | None]:
    """(supplier, problem). The longest supplier name written in the question wins; two equally good names is a problem."""
    asked = " ".join(_words(question))
    found: dict[str, int] = {}
    for name in suppliers:
        words = _words(name)
        for size in (len(words), 2):  # the whole name, or its first two words ("Harbour Lane")
            phrase = " ".join(words[:size])
            if size and len(words) >= size and re.search(rf"\b{re.escape(phrase)}\b", asked):
                found[name] = max(found.get(name, 0), size)
    if not found:
        return None, None
    best = max(found.values())
    top = sorted(n for n, size in found.items() if size == best)
    if len(top) > 1:
        return None, f"More than one supplier fits: {', '.join(top)}. Please use the full name."
    return top[0], None


def period_of(question: str, docs: list[Doc]) -> tuple[date | None, date | None, str, str | None]:
    """(first day, last day, words for the answer, problem)."""
    year_match = re.search(r"\b(20\d{2})\b", question)
    month = next((i for i, m in enumerate(MONTHS, 1) if re.search(rf"\b{m}\b", question, re.I)), None)
    year = int(year_match[1]) if year_match else None
    if month is None and year is None:
        return None, None, "in all the documents", None
    if month is None and year is not None:
        return date(year, 1, 1), date(year, 12, 31), f"in {year}", None
    assert month is not None
    if year is None:
        issued = (d.extraction.value("issue_date") or "" for d in docs)
        years = {i[:4] for i in issued if i[5:7] == f"{month:02d}"}
        if not years:
            return None, None, "", f"No document is dated in {MONTHS[month - 1].title()}."
        if len(years) > 1:
            return None, None, "", f"Which year? Write it like '{MONTHS[month - 1].title()} {max(years)}'."
        year = int(years.pop())
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, date.fromordinal(end.toordinal() - 1), f"in {MONTHS[month - 1].title()} {year}", None


def totals(
    docs: list[Doc], supplier: str | None = None, start: date | None = None, end: date | None = None,
    kinds: set[str] | None = None, period: str = "in all the documents",
) -> Totals:
    """Exact decimal sums of the saved totals. Documents still in review are listed, not counted."""
    result = Totals(supplier, period)
    for doc in docs:
        ex = doc.extraction
        total, issued = ex.value("total"), ex.value("issue_date")
        if not total or not issued or ex.doc_type.value not in (kinds or {"invoice", "receipt", "bill"}):
            continue
        if supplier and (ex.value("supplier") or "").lower() != supplier.lower():
            continue
        day = date.fromisoformat(issued)
        if (start and day < start) or (end and day > end):
            continue
        if not doc.counts:
            result.in_review.append(doc.name)
            continue
        currency = ex.value("currency") or "?"
        amount = Decimal(total)
        result.counted.append(Counted(doc.id, doc.name, ex.value("supplier") or "", ex.doc_type.value, issued, currency, amount))
        result.sums[currency] = result.sums.get(currency, Decimal(0)) + amount
    return result


def passages_of(docs: list[Doc]) -> list[Passage]:
    return [Passage(d.id, d.name, page, sents) for d in docs for page, sents in chunk_pages(["\n".join(p) for p in d.pages])]


def ask(docs: list[Doc], question: str) -> Answer:
    question = question.strip()
    if not docs:
        return Answer("refusal", "There are no documents yet. Add some first.")
    if MONEY_WORDS.search(question):
        return _ask_totals(docs, question)
    hits = search(passages_of(docs), question)
    return Answer("passages", "", hits=hits) if hits else Answer("refusal", NOT_FOUND)


def _ask_totals(docs: list[Doc], question: str) -> Answer:
    suppliers = sorted({s for d in docs if (s := d.extraction.value("supplier"))})
    supplier, problem = find_supplier(question, suppliers)
    if problem:
        return Answer("refusal", problem)
    if not supplier and (named := _named(question)):
        return Answer("refusal", f"I do not know a supplier called {named}. Suppliers I know: {', '.join(suppliers) or 'none'}.")
    if RELATIVE.search(question):
        return Answer("refusal", "I can only work with a month and year such as 'March 2026', not relative dates.")
    start, end, period, problem = period_of(question, docs)
    if problem:
        return Answer("refusal", problem)
    kinds = {KINDS[w] for w in re.findall(r"[a-z]+", question.lower()) if w in KINDS} or None
    result = totals(docs, supplier, start, end, kinds, period)
    return Answer("totals", result.text(), totals=result)


def _named(question: str) -> str | None:
    """A capitalised name after to/from/with/at that is not a month: a supplier the question names."""
    for m in re.finditer(r"\b(?:to|from|with|at|pay|paid|owe)\s+((?:[A-Z][\w&.'-]*\s?)+)", question):
        name = m[1].strip()
        if name.lower() not in MONTHS and not re.fullmatch(r"20\d{2}", name):
            return name
    return None
