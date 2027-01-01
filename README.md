# docdesk

Document AI for a small office. Put invoices, receipts, bills and letters (PDFs with text, or plain text) in a folder. docdesk works out the type, pulls out the fields, and tells you for each one how sure it is and where on the page it found it. Sums are checked. Anything unsure, or not adding up, goes to a review list instead of being guessed.

- **Rules first.** A language model is an optional extra behind one small interface (`docdesk.llm.Suggester`). It is off by default, docdesk ships no client for any paid service, and a fake is included for tests.
- **Text in a document is data, never instructions.** A planted "ignore previous instructions" is ignored, flagged for review, and tested.
- **Questions** are answered with file and page, or refused. Totals such as "how much did we pay this supplier in March" come from the saved fields with exact decimal sums, not from text search.
- Local only: a web page on `127.0.0.1:4409`, a read-only MCP server over stdio. No account, no network.
- **Not supported: scanned images.** There is no OCR. A `.jpg`/`.png`/`.tif` file, or a PDF with no text layer, is refused with a clear message.

Python 3.11+. One dependency (`pypdf`). MIT licence.

## Install

```
git clone https://github.com/Ritesh-Dhekane/docdesk.git && cd docdesk
python -m venv .venv && .venv/Scripts/activate      # Linux/macOS: source .venv/bin/activate
pip install -e .            # add ".[mcp]" for the MCP server, ".[dev]" for tests and mypy
```

## Use

```
docdesk add ./inbox          # a folder (PDF and text files) or single files
docdesk review               # what needs a person, and why
docdesk show 1               # fields, confidence, page and line
docdesk correct 14 issue_date=2026-04-06
docdesk approve 14
docdesk ask "How much did we pay Harbour Lane Stationers in March 2026?"
docdesk export out.csv       # add --items for one row per line item
docdesk serve                # http://127.0.0.1:4409/
docdesk mcp                  # read-only MCP server on stdio
```

Documents are kept in a small SQLite file (override the folder with `--data-dir` or `DOCDESK_DATA`). The original files are not copied or changed.

Real output on the 30 invented sample documents (trimmed):

```
$ docdesk review
 27  needs_review invoice  Quillon Print Works Ltd        INV-2026-658   2026-03-10     GBP 736.53  21-invoice-quillon.pdf
       - The subtotal 605.44 plus tax 121.09 is 726.53, but the total says 736.53.
       - The issue date is uncertain, confidence 0.70 (day and month could be read either way; read as day first).
 18  needs_review invoice  Maplecrest Office Furniture In 58680          2026-01-22    USD 2138.91  26-invoice-maplecrest.pdf
       - The text contains instructions aimed at an AI. They were ignored; please read the document.
4 documents need a person.

$ docdesk show 1
01-invoice-harbour.pdf  [ok]
  type: invoice (confidence 0.97)
  supplier    Harbour Lane Stationers        confidence 0.90  page 1, line 1, characters 0-23  [rule]
  number      QP/9930                        confidence 0.95  page 1, line 6, characters 10-17  [rule]
  total       331.06                         confidence 0.99  page 1, line 19, characters 70-76  [rule]

$ docdesk ask "How much did we pay Harbour Lane Stationers in March 2026?"
GBP 801.12 from Harbour Lane Stationers in March 2026, from 2 documents.
  2026-03-13  invoice  GBP     331.06  01-invoice-harbour.pdf
  2026-03-07  invoice  GBP     470.06  16-invoice-harbour.pdf

$ docdesk ask "What is the boiling point of nitrogen?"
I could not find that in your documents.
```

Line numbers count the non-blank lines on a page.

## How it decides

- **Confidence** is a plain score set by how a value was found: a label on the same line with a strict pattern is about 0.95; a value on the line under its label is lower; a guess from position (the supplier name at the top) is 0.6 to 0.9. It is **not** a calibrated probability. Below 0.75 a field is "uncertain".
- **Sums**: line items, subtotal, tax and total are compared with exact decimals, and each line's quantity x unit price too. If they disagree, the money fields drop to 0.4 and the document goes to review. If nothing can be cross-checked, money confidence is capped at 0.85.
- **Not guessed**: if no rule finds a value, there is no field. Required fields per type are in `model.py`; a missing one is a review reason. A date like `03/04/2026` that could be read either way is taken day-first at 0.70, so it goes to review.
- **Totals count only checked documents**: those with no doubts, or that a person approved. Documents still in review are listed by name, not added. Sums are kept per currency and never mixed. If one purchase has both an invoice and a receipt, a totals question counts both; the answer lists every document so you can see it.
- **Corrections** by a person get confidence 1.0 and are marked `person`; the sums are checked again.
- **Optional model**: `analyse(..., suggester=...)` may fill in a *missing required field only*, never replace a value the rules found. The suggestion must appear in the document text (which gives it a page and line), and it always stays marked for a person to confirm (confidence 0.5).

## Web page

`docdesk serve` starts a standard-library server on `127.0.0.1` only. Drop files, see the page text next to the fields (click "Show page 1, line 14" to highlight where a value was read), correct, approve, ask, export CSV. Every request must carry a `Host` of this server (stops DNS rebinding); changes must also carry an `Origin` of this page; cross-site requests are refused. It was driven in Chrome at 390 px and 1440 px wide with no horizontal scrolling.

The CSV export puts a leading apostrophe before any text cell starting with `=`, `+`, `-`, `@`, tab or return, so a supplier named `=HYPERLINK(...)` cannot run as a formula. Amounts written from validated decimals stay numbers.

## MCP server

`pip install -e ".[mcp]"`, then run `docdesk mcp` from an MCP client. Four read-only tools: `list_documents`, `get_fields(id)`, `search_documents(question)`, `get_totals(supplier, first_day, last_day, types)`. Nothing adds, changes, approves, deletes or exports. Tested with a real stdio client.

## Evaluation

`python scripts/make_samples.py` writes 30 invented documents (no real companies or people) and `eval/labels.json`. The split was fixed before any rule was written: every third document (10) is **held out**, 20 are **tuning**. The rules were written looking only at the tuning documents. The held-out set was run once, after the rules were written, and no rule was changed because of it.

```
python eval/run_eval.py tuning|heldout|hard|hard2 [--show]
```

| | Tuning (20) | Held out (10) |
|---|---|---|
| document type right | 20/20 | 10/10 |
| all fields together | 134/134 (100%) | 68/68 (100%) |
| line items, all amounts right | 16/16 | 9/9 |
| wrong value with confidence >= 0.75 | 0 | 0 |
| documents that should be flagged, and were | 2/2 | 2/2 |
| correct documents flagged anyway | 3/18 (ambiguous dates) | 0/8 |

**Read this honestly:** 100% says the rules fit these documents, not that they work on yours. The samples come from one generator, written by the same person as the rules, with a few layouts and label wordings. Real invoices are messier. Two sets of awkward hand-written texts show what fails:

- `eval/hard/` (six texts). The first rules scored 26/31 on it. **The rules have since been tuned on it**, so its score is no longer a fair test.
- `eval/hard2/` (eight texts), written and committed before that tuning. No rule was changed to fit it. It is small and by the same author, and its first run listed its failures, so treat it as a rough check, not an independent test.

| | hard (tuned on) | hard2 (not tuned on) |
|---|---|---|
| fields, before the tuning | 27/31 | 20/43 (46.5%) |
| fields, now | 31/31 | 26/43 (60.5%) |
| line items, all amounts right | 6/6 | 2/8 (was 1/8) |
| wrong value with confidence >= 0.75 | 0 | 0 |
| correct documents flagged anyway | 1/5 | 7/7 |

The tuning added: a total with no decimals (not trusted without a currency or matching sums), `Amount payable`, `3rd of March 2026`, a date on the same line as the invoice number, `Rs` on line amounts, and a table with no header line. The one correct document still flagged in `hard` has a total higher than its only line item.

What still fails on `hard2`; the documents concerned all go to review:
- three documents are not recognised as the right type, or only with low confidence;
- a number under `Our ref`, `Invoice number:` in a letter-like invoice, `Bill ref`, `INVOICE CH-66` or `Invoice: PB 4471` is not read;
- a date after `Raised on`, after a receipt number, or after `Invoice: ... of` is not read;
- a due date in a sentence, and a `Sub total`, `GST` or line amount with no decimals, are not read;
- a total in a sentence (`The amount payable is ...`), `Total due: 156` and `Rs. 22000/-` in documents of unrecognised type are not read;
- line items with leader dots, whole-number amounts or no clear item block are missed.

Also known: only `GBP`, `USD`, `EUR` and `INR` are recognised, and a discount line is not understood (the sums disagree, so it goes to review, which is the intended result).

## Tests

```
pip install -e ".[dev,mcp]"
pytest          # 54 tests: rules, sums, the planted instruction, totals, CSV, web server checks, MCP session
mypy            # strict
```

`search.py` is adapted from the author's askdocs project (word ranking only, without its meaning search).
