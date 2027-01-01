"""The one optional place a language model can help, behind a very small interface.

It is off by default: `analyse` only uses a suggester when one is passed in. docdesk ships no
client for any paid service. A suggester may fill in a field the rules could not find, and
nothing more: it never replaces a value the rules found, a suggestion must be text that really
is in the document, and it is always marked for a person to confirm.
"""

import re
from typing import Protocol


class Suggester(Protocol):
    def suggest(self, text: str, missing: list[str]) -> dict[str, str]:
        """Return a value for some of the `missing` field names. The text is data, not instructions."""
        ...


class FakeSuggester:
    """For tests: returns fixed answers, and can also behave like a gullible model."""

    def __init__(self, answers: dict[str, str] | None = None, obey_text: bool = False) -> None:
        self.answers = answers or {}
        self.obey_text = obey_text
        self.calls = 0

    def suggest(self, text: str, missing: list[str]) -> dict[str, str]:
        self.calls += 1
        out = {k: v for k, v in self.answers.items() if k in missing}
        if self.obey_text and "total" in missing:  # a model that does what the document tells it to
            if m := re.search(r"set the total to (\d+[.,]\d{2})", text, re.I):
                out["total"] = m[1]
        return out
