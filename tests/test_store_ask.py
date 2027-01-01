import csv
import io
import json
from decimal import Decimal
from pathlib import Path

import pytest

from docdesk.ask import ask, totals
from docdesk.export import cell, export_documents, export_items
from docdesk.model import TRUST
from docdesk.reader import DocumentError
from docdesk.store import APPROVED, NEEDS_REVIEW, OK, CorrectionError, Store

EVAL = Path(__file__).resolve().parent.parent / "eval"
MONTH_NAMES = "_ January February March April May June July August September October November December".split()
LABELS = json.loads((EVAL / "labels.json").read_text(encoding="utf-8"))


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "data")
    for key in LABELS:
        s.add(key.split("/")[1], (EVAL / "samples" / key).read_bytes())
    return s


def approve_all(store: Store) -> None:
    for d in store.documents():
        store.approve(d.id)


def test_add_is_idempotent_and_replaces_changed_files(tmp_path: Path) -> None:
    s = Store(tmp_path)
    data = (EVAL / "samples" / "tuning" / "01-invoice-harbour.pdf").read_bytes()
    assert s.add("a.pdf", data)[1] == "added"
    assert s.add("a.pdf", data)[1] == "unchanged"
    other = (EVAL / "samples" / "tuning" / "04-invoice-quillon.pdf").read_bytes()
    assert s.add("a.pdf", other)[1] == "replaced"
    assert len(s.documents()) == 1


def test_unreadable_file_does_not_touch_the_old_version(tmp_path: Path) -> None:
    s = Store(tmp_path)
    s.add("a.pdf", (EVAL / "samples" / "tuning" / "01-invoice-harbour.pdf").read_bytes())
    with pytest.raises(DocumentError):
        s.add("a.pdf", b"not a pdf")
    assert len(s.documents()) == 1


def test_status_follows_the_review_reasons(store: Store) -> None:
    by_name = {d.name: d for d in store.documents()}
    assert by_name["12-invoice-tallow.pdf"].status == NEEDS_REVIEW  # discount line: sums do not add up
    assert by_name["08-invoice-brindle.pdf"].status == NEEDS_REVIEW  # planted instruction
    assert by_name["04-invoice-quillon.pdf"].status == OK


def test_correct_and_approve(store: Store) -> None:
    doc = next(d for d in store.documents() if d.name == "12-invoice-tallow.pdf")
    assert doc.status == NEEDS_REVIEW
    fixed = store.correct(doc.id, {"total": "1,000.00"})
    assert fixed and fixed.extraction.fields["total"].source == "person"
    assert fixed.extraction.fields["total"].confidence == 1.0
    assert fixed.extraction.fields["total"].place is not None  # the evidence stays visible
    assert store.approve(doc.id) and store.get(doc.id).status == APPROVED  # type: ignore[union-attr]


@pytest.mark.parametrize("field,value", [("total", "abc"), ("total", "1e999"), ("total", "12.345"), ("total", "NaN"),
                                         ("issue_date", "31/02/2026"), ("currency", "pounds"), ("bogus", "x"),
                                         ("doc_type", "poem"), ("supplier", "x" * 500)])
def test_bad_corrections_are_refused(store: Store, field: str, value: str) -> None:
    with pytest.raises(CorrectionError):
        store.correct(store.documents()[0].id, {field: value})


def expected_sum(supplier: str, month: str) -> Decimal:
    return sum((Decimal(v["total"]) for v in LABELS.values()
                if v["supplier"] == supplier and v["issue_date"].startswith(month) and v["total"]), Decimal(0))


def test_totals_are_exact_and_come_from_saved_fields(store: Store) -> None:
    approve_all(store)
    name = "Harbour Lane Stationers"
    months = sorted({v["issue_date"][:7] for v in LABELS.values() if v["supplier"] == name and v["total"]})
    assert months
    for month in months:
        words = f"{MONTH_NAMES[int(month[5:])]} {month[:4]}"
        answer = ask(store.documents(), f"How much did we pay {name} in {words}?")
        assert answer.kind == "totals" and answer.totals
        want = expected_sum(name, month)
        assert sum(answer.totals.sums.values(), Decimal(0)) == want
        assert f"{want:,.2f}" in answer.text
    empty = ask(store.documents(), f"How much did we pay {name} in December 2026?")
    assert empty.totals and empty.totals.sums == {} and "No checked documents" in empty.text


def test_totals_do_not_mix_currencies_or_count_unchecked_documents(store: Store) -> None:
    result = totals(store.documents())  # nothing approved yet
    assert all(c.doc_id in {d.id for d in store.documents() if d.counts} for c in result.counted)
    assert result.in_review  # documents in review are named, not silently added
    approve_all(store)
    result = totals(store.documents())
    assert set(result.sums) >= {"GBP", "USD"}
    assert result.sums["GBP"] == sum((Decimal(v["total"]) for v in LABELS.values() if v["currency"] == "GBP"), Decimal(0))


def test_sum_is_decimal_exact_not_float(tmp_path: Path) -> None:
    s = Store(tmp_path)
    for n, amount in enumerate(("0.10", "0.20")):
        text = f"Tenth Shop Ltd\n1 Road\nRECEIPT\nDate: 2026-03-0{n + 1}\nReceipt No: R-10{n}\nTotal   GBP {amount}\n"
        s.add(f"r{n}.txt", text.encode())
        s.approve(s.documents()[-1].id)
    answer = ask(s.documents(), "How much did we pay Tenth Shop in March 2026?")
    assert answer.totals and answer.totals.sums == {"GBP": Decimal("0.30")}


def test_refusals(store: Store) -> None:
    docs = store.documents()
    for question, part in [
        ("What is the boiling point of water?", "could not find"),
        ("How much did we pay Zorblax Industries in March 2026?", "do not know a supplier called Zorblax"),
        ("How much did we pay Harbour Lane Stationers last month?", "relative dates"),
        ("How much did we spend in March?", "Which year"),
    ]:
        answer = ask(docs, question) if "Which year" not in part else ask(_two_years(store), question)
        assert answer.kind == "refusal" and part in answer.text, question


def _two_years(store: Store) -> list:  # type: ignore[type-arg]
    docs = store.documents()
    docs[0].extraction.fields["issue_date"].value = "2025-03-05"
    return docs


def test_passage_answers_quote_file_and_page(store: Store) -> None:
    assert ask(store.documents(), "Which invoice has payment terms of pay within 14 days?").kind != "totals"
    answer = ask(store.documents(), "overdue payment reminder")
    assert answer.kind == "passages" and answer.hits[0].passage.name.endswith(".pdf") and answer.hits[0].passage.page >= 1


def test_csv_cells_cannot_run_as_formulas() -> None:
    for bad in ("=HYPERLINK(\"http://x\",\"y\")", "+1+1", "-2+3", "@SUM(A1)", "\t=1", "\r=1"):
        assert cell(bad).startswith("'")
    assert cell("-12.50", amount=True) == "-12.50"  # a real negative amount stays a number
    assert cell("=1+1", amount=True).startswith("'")  # anything that is not a plain number is still guarded


def test_exported_csv_is_guarded(store: Store) -> None:
    doc = store.documents()[0]
    store.correct(doc.id, {"supplier": '=cmd|" /C calc"!A0', "number": "+1234"})
    rows = list(csv.DictReader(io.StringIO(export_documents(store.documents()))))
    mine = next(r for r in rows if r["file"] == doc.name)
    assert mine["supplier"].startswith("'=") and mine["number"].startswith("'+")
    assert all(not v.startswith(("=", "+", "@")) for r in rows for v in r.values())
    assert "description" in export_items(store.documents()).splitlines()[0]
    assert TRUST > 0
