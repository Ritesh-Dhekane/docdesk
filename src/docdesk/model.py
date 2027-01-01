"""The data docdesk passes around: fields with a confidence and the place they were found."""

from dataclasses import dataclass, field
from typing import Any

# Below this a field is not trusted and the document goes to the review list.
TRUST = 0.75

FIELD_NAMES = ("supplier", "number", "issue_date", "due_date", "currency", "subtotal", "tax", "total")
REQUIRED = {
    "invoice": ("supplier", "number", "issue_date", "currency", "total"),
    "receipt": ("supplier", "issue_date", "currency", "total"),
    "bill": ("supplier", "number", "issue_date", "currency", "total"),
    "letter": ("supplier", "issue_date"),
}
DOC_TYPES = tuple(REQUIRED)


@dataclass
class Place:
    """Where a value was read: page and line (counting non-blank lines from 1) and the character span."""

    page: int
    line: int
    start: int
    end: int

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Place":
        return cls(int(data["page"]), int(data["line"]), int(data["start"]), int(data["end"]))


@dataclass
class Field:
    value: str
    confidence: float
    place: Place | None = None
    source: str = "rule"  # rule, model or person
    note: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Field":
        place = Place.from_dict(data["place"]) if data.get("place") else None
        return cls(str(data["value"]), float(data["confidence"]), place, str(data.get("source", "rule")), str(data.get("note", "")))


@dataclass
class LineItem:
    description: str
    amount: str
    quantity: str | None = None
    unit_price: str | None = None
    confidence: float = 0.9
    place: Place | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LineItem":
        place = Place.from_dict(data["place"]) if data.get("place") else None
        return cls(str(data["description"]), str(data["amount"]), data.get("quantity"), data.get("unit_price"),
                   float(data.get("confidence", 0.9)), place)


@dataclass
class Extraction:
    doc_type: Field
    fields: dict[str, Field] = field(default_factory=dict)
    items: list[LineItem] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # reasons for the review list
    notes: list[str] = field(default_factory=list)  # things worth knowing that do not block

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Extraction":
        return cls(
            Field.from_dict(data["doc_type"]),
            {k: Field.from_dict(v) for k, v in data["fields"].items()},
            [LineItem.from_dict(i) for i in data["items"]],
            [str(p) for p in data["problems"]],
            [str(n) for n in data.get("notes", [])],
        )

    def value(self, name: str) -> str | None:
        found = self.fields.get(name)
        return found.value if found else None
