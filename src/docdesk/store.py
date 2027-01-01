"""SQLite store: each document with its page text, its extraction, and its review status."""

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from docdesk.analyse import analyse
from docdesk.check import review
from docdesk.llm import Suggester
from docdesk.model import DOC_TYPES, FIELD_NAMES, Extraction, Field
from docdesk.reader import clean_line, safe_name

# Bump when the rules change, so documents are read again the next time they are added.
ANALYSER_VERSION = "1"
NEEDS_REVIEW, OK, APPROVED = "needs_review", "ok", "approved"
AMOUNT_FIELDS = ("subtotal", "tax", "total")
MAX_TEXT = 200


class CorrectionError(Exception):
    """A corrected value that cannot be used; the message is meant for the person."""


def default_data_dir() -> Path:
    if env := os.environ.get("DOCDESK_DATA"):
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "docdesk"


@dataclass
class Doc:
    id: int
    name: str
    status: str
    pages: list[list[str]]
    extraction: Extraction

    @property
    def counts(self) -> bool:
        """Only documents nobody needs to look at, or that a person approved, feed totals."""
        return self.status in (OK, APPROVED)


class Store:
    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = root / "docdesk.db"
        with self._db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, "
                "hash TEXT NOT NULL, status TEXT NOT NULL, pages TEXT NOT NULL, extraction TEXT NOT NULL)"
            )

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=30)
        try:
            with db:  # one transaction
                yield db
        finally:
            db.close()

    @staticmethod
    def _doc(row: tuple[int, str, str, str, str]) -> Doc:
        return Doc(row[0], row[1], row[2], json.loads(row[3]), Extraction.from_dict(json.loads(row[4])))

    def documents(self) -> list[Doc]:
        with self._db() as db:
            rows = db.execute("SELECT id, name, status, pages, extraction FROM docs ORDER BY name").fetchall()
        return [self._doc(r) for r in rows]

    def get(self, doc_id: int) -> Doc | None:
        with self._db() as db:
            row = db.execute("SELECT id, name, status, pages, extraction FROM docs WHERE id = ?", (doc_id,)).fetchone()
        return self._doc(row) if row else None

    def add(self, name: str, data: bytes, suggester: Suggester | None = None) -> tuple[Doc, str]:
        """Read and store a file. A changed file with a known name replaces the old version (and any corrections)."""
        name = safe_name(name)
        digest = hashlib.sha256(ANALYSER_VERSION.encode() + (b"+model" if suggester else b"") + data).hexdigest()
        with self._db() as db:
            old = db.execute("SELECT id, hash FROM docs WHERE name = ?", (name,)).fetchone()
        if old and old[1] == digest and (doc := self.get(old[0])):
            return doc, "unchanged"
        pages, ex = analyse(name, data, suggester)  # raises before the old version is touched
        status = NEEDS_REVIEW if ex.problems else OK
        with self._db() as db:
            if old:
                db.execute("DELETE FROM docs WHERE id = ?", (old[0],))
            cursor = db.execute(
                "INSERT INTO docs(name, hash, status, pages, extraction) VALUES (?, ?, ?, ?, ?)",
                (name, digest, status, json.dumps(pages), json.dumps(asdict(ex))),
            )
        assert cursor.lastrowid is not None
        return Doc(cursor.lastrowid, name, status, pages, ex), "replaced" if old else "added"

    def remove(self, doc_id: int) -> None:
        with self._db() as db:
            db.execute("DELETE FROM docs WHERE id = ?", (doc_id,))

    def _save(self, doc: Doc) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE docs SET status = ?, extraction = ? WHERE id = ?",
                (doc.status, json.dumps(asdict(doc.extraction)), doc.id),
            )

    def correct(self, doc_id: int, changes: dict[str, str]) -> Doc | None:
        """Replace field values with what a person typed. An empty value removes the field.
        The sums and the review reasons are worked out again; the status goes back to what they say."""
        doc = self.get(doc_id)
        if doc is None:
            return None
        ex = doc.extraction
        for name, raw in changes.items():
            value = raw.strip()
            if name == "doc_type":
                if value not in DOC_TYPES:
                    raise CorrectionError(f"The type must be one of: {', '.join(DOC_TYPES)}.")
                ex.doc_type = Field(value, 1.0, None, "person")
            elif name in FIELD_NAMES:
                if not value:
                    ex.fields.pop(name, None)
                    continue
                old = ex.fields.get(name)
                ex.fields[name] = Field(_valid(name, value), 1.0, old.place if old else None, "person")
            else:
                raise CorrectionError(f"Unknown field: {name[:40]}")
        review(ex, "\n".join(ln for page in doc.pages for ln in page))
        doc.status = NEEDS_REVIEW if ex.problems else OK
        self._save(doc)
        return doc

    def approve(self, doc_id: int) -> Doc | None:
        doc = self.get(doc_id)
        if doc:
            doc.status = APPROVED
            self._save(doc)
        return doc


def _valid(name: str, value: str) -> str:
    if len(value) > MAX_TEXT:
        raise CorrectionError(f"The {name.replace('_', ' ')} is longer than {MAX_TEXT} characters.")
    if name in AMOUNT_FIELDS:
        try:
            amount = Decimal(value.replace(",", ""))
            if not amount.is_finite() or abs(amount) >= Decimal(10) ** 12 or amount != amount.quantize(Decimal("0.01")):
                raise InvalidOperation
        except InvalidOperation:
            raise CorrectionError(f"The {name} must be a number with at most two decimals, such as 1234.50.") from None
        return f"{amount:.2f}"
    if name in ("issue_date", "due_date"):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            raise CorrectionError(f"The {name.replace('_', ' ')} must look like 2026-03-14.") from None
    if name == "currency":
        if not re.fullmatch(r"[A-Za-z]{3}", value):
            raise CorrectionError("The currency must be a three-letter code such as GBP.")
        return value.upper()
    return " ".join(clean_line(value).split())
