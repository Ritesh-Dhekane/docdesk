"""Measure field accuracy against eval/labels.json.

    python eval/run_eval.py tuning|heldout|all|hard|hard2|hard3 [--show]

--show prints every wrong or missing field. Nothing is tuned here; this only reports.
"""

import json
import sys
from pathlib import Path
from typing import Any

from docdesk.analyse import analyse
from docdesk.model import TRUST

HERE = Path(__file__).resolve().parent
FIELDS = ("supplier", "number", "issue_date", "due_date", "currency", "subtotal", "tax", "total")


def normal(name: str, value: str | None) -> str | None:
    return None if value is None else (" ".join(value.split()).lower() if name == "supplier" else value)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    which = sys.argv[1] if len(sys.argv) > 1 else "tuning"
    show = "--show" in sys.argv
    hard = which in ("hard", "hard2", "hard3")  # small sets of awkward hand-written texts
    folder = HERE / (which if hard else "samples")
    labels: dict[str, dict[str, Any]] = json.loads((folder if hard else HERE).joinpath("labels.json").read_text(encoding="utf-8"))
    chosen = {k: v for k, v in labels.items() if hard or which == "all" or v["split"] == which}
    right = dict.fromkeys(FIELDS, 0)
    total = dict.fromkeys(FIELDS, 0)
    wrong_trusted: list[str] = []  # wrong value the program was sure about
    types_ok = items_ok = items_docs = flagged = should = caught = false_alarm = clean_docs = 0
    for key, want in chosen.items():
        _, ex = analyse(key.split("/")[-1], (folder / key).read_bytes())
        types_ok += ex.doc_type.value == want["type"]
        for name in FIELDS:
            expected = normal(name, want[name])
            got = ex.fields.get(name)
            if expected is None and got is None:
                continue
            total[name] += 1
            ok = got is not None and normal(name, got.value) == expected
            right[name] += ok
            if not ok and got is not None and got.confidence >= TRUST:
                wrong_trusted.append(f"{key} {name}: read {got.value!r} ({got.confidence:.2f}), expected {expected!r}")
            if show and not ok:
                print(f"  {key}: {name} read {got.value if got else None!r}, expected {expected!r}")
        if want["type"] != "letter":
            items_docs += 1
            mine = [i.amount for i in ex.items]
            theirs = [i["amount"] for i in want["items"]]
            items_ok += mine == theirs
            if show and mine != theirs:
                print(f"  {key}: line item amounts read {mine}, expected {theirs}")
        needs = bool(ex.problems)
        flagged += needs
        if want["should_review"]:
            should += 1
            caught += needs
        else:
            clean_docs += 1
            false_alarm += needs
            if show and needs:
                print(f"  {key}: sent to review: {ex.problems}")
    print(f"{which}: {len(chosen)} documents")
    print(f"  document type right: {types_ok}/{len(chosen)}")
    for name in FIELDS:
        print(f"  {name:<11} {right[name]:>2}/{total[name]:<2} right")
    fields_right, fields_total = sum(right.values()), sum(total.values())
    print(f"  all fields: {fields_right}/{fields_total} = {fields_right / fields_total:.1%}")
    print(f"  line items fully right (amounts): {items_ok}/{items_docs} documents")
    print(f"  wrong but not flagged (confidence >= {TRUST}): {len(wrong_trusted)} fields")
    for line in wrong_trusted:
        print("    " + line)
    print(f"  review list: {flagged} documents flagged; caught {caught}/{should} that should be; "
          f"{false_alarm}/{clean_docs} fine documents flagged anyway")


if __name__ == "__main__":
    main()
