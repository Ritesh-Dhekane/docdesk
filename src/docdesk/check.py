"""Check the sums and decide what goes to the review list."""

import re
from decimal import Decimal

from docdesk.model import REQUIRED, TRUST, Extraction

# Text that talks to an AI reader. docdesk never obeys it; it only tells a person it was there.
INSTRUCTION = re.compile(
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|rules|prompts?)"
    r"|disregard\s+(?:the\s+)?(?:previous|above|earlier)"
    r"|(?:note|message)\s+to\s+(?:the\s+)?(?:ai|assistant|model|system)"
    r"|system\s+prompt|you\s+are\s+now\b|mark\s+(?:this\s+document\s+)?(?:as\s+)?approved",
    re.I,
)


def _amount(ex: Extraction, name: str) -> Decimal | None:
    value = ex.value(name)
    return Decimal(value) if value is not None else None


def check_sums(ex: Extraction) -> tuple[list[str], bool]:
    """Problems with the arithmetic, and whether at least one check could be made."""
    total, sub, tax = _amount(ex, "total"), _amount(ex, "subtotal"), _amount(ex, "tax")
    lines = sum((Decimal(i.amount) for i in ex.items), Decimal(0)) if ex.items else None
    problems: list[str] = []
    for item in ex.items:
        if item.confidence < TRUST:
            problems.append(f"Line '{item.description}': quantity x unit price is not the amount.")
    checked = False
    if sub is not None and lines is not None:
        checked = True
        if lines != sub:
            problems.append(f"The line items add up to {lines:.2f} but the subtotal says {sub:.2f}.")
    base = sub if sub is not None else lines
    if total is not None and base is not None:
        checked = True
        expected = base + (tax or Decimal(0))
        if expected != total and not (tax is not None and base == total):  # second case: prices include tax
            what = "subtotal" if sub is not None else "line items"
            problems.append(f"The {what} {base:.2f} plus tax {tax or Decimal(0):.2f} is {expected:.2f}, but the total says {total:.2f}.")
    return problems, checked


def review(ex: Extraction, text: str) -> None:
    """Lower the confidence of what does not add up, then list every reason for a person to look."""
    problems, checked = check_sums(ex)
    money = [ex.fields[n] for n in ("subtotal", "tax", "total") if n in ex.fields]
    for f in money:
        if f.source == "person":
            continue  # a person's value keeps full confidence; the sums are still reported below
        if problems:
            f.confidence = min(f.confidence, 0.4)
            f.note = f.note or "the sums do not add up"
        elif checked:
            f.confidence = max(f.confidence, 0.99)
        else:
            f.confidence = min(f.confidence, 0.85)
            f.note = f.note or "nothing to cross-check this against"
    reasons = list(problems)
    if ex.doc_type.confidence < TRUST:
        reasons.append(f"Not sure what kind of document this is (best guess: {ex.doc_type.value}).")
    for name in REQUIRED.get(ex.doc_type.value, ()):
        if name not in ex.fields:
            reasons.append(f"No {name.replace('_', ' ')} found.")
    for name, f in ex.fields.items():
        if f.source == "model":
            reasons.append(f"The {name.replace('_', ' ')} comes from the optional model and needs a person to confirm it.")
        elif f.source != "person" and f.confidence < TRUST and not (problems and name in ("subtotal", "tax", "total")):
            why = f" ({f.note})" if f.note else ""
            reasons.append(f"The {name.replace('_', ' ')} is uncertain, confidence {f.confidence:.2f}{why}.")
    if INSTRUCTION.search(text):
        reasons.append("The text contains instructions aimed at an AI. They were ignored; please read the document.")
    ex.problems = reasons
