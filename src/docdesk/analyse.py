"""From file bytes to an Extraction: read, apply the rules, optionally ask a suggester, then check."""

import re

from docdesk.check import review
from docdesk.llm import Suggester
from docdesk.model import REQUIRED, Extraction, Field, Place
from docdesk.reader import read_pages
from docdesk.rules import CODES, extract_fields, find_date, parse_amount

MODEL_CONFIDENCE = 0.5  # below the trust line on purpose: a model's answer always gets a person's look


def analyse(name: str, data: bytes, suggester: Suggester | None = None) -> tuple[list[list[str]], Extraction]:
    pages = read_pages(name, data)
    return pages, analyse_pages(pages, suggester)


def analyse_pages(pages: list[list[str]], suggester: Suggester | None = None) -> Extraction:
    ex = extract_fields(pages)
    text = "\n".join(line for page in pages for line in page)
    if suggester is not None:
        _ask_model(ex, pages, text, suggester)
    review(ex, text)
    return ex


def _ask_model(ex: Extraction, pages: list[list[str]], text: str, suggester: Suggester) -> None:
    missing = [n for n in REQUIRED.get(ex.doc_type.value, ()) if n not in ex.fields]
    if not missing:
        return
    notes: list[str] = []
    for name, value in suggester.suggest(text, missing).items():
        if name not in missing or not isinstance(value, str):
            continue  # never replace what the rules found, never add a field nobody asked for
        place = _locate(pages, value)
        clean = _clean(name, value)
        if place is None or clean is None:
            notes.append(f"The model suggested a {name.replace('_', ' ')} that is not in the document. Ignored.")
            continue
        ex.fields[name] = Field(clean, MODEL_CONFIDENCE, place, "model", "suggested by the optional model")
    ex.notes = notes


def _locate(pages: list[list[str]], value: str) -> Place | None:
    """The suggestion must appear in the document; that is where its evidence comes from."""
    needle = value.strip().lower()
    if not needle:
        return None
    for p, lines in enumerate(pages, 1):
        for n, line in enumerate(lines, 1):
            at = line.lower().find(needle)
            if at >= 0:
                return Place(p, n, at, at + len(needle))
    return None


def _clean(name: str, value: str) -> str | None:
    value = value.strip()
    if name in ("subtotal", "tax", "total"):
        amount = parse_amount(value)
        return None if amount is None else f"{amount:.2f}"
    if name in ("issue_date", "due_date"):
        found = find_date(value)
        return found[0].isoformat() if found else None
    if name == "currency":
        return value.upper() if value.upper() in CODES else None
    return value or None
